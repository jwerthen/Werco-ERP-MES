/**
 * RecordChangeDialog — the two creates behind POST /part-change-log: an engineering change and a
 * floor suggestion. Non-optimistic; a dirty form asks before it is discarded.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import api from '../../../services/api';
import { ToastProvider } from '../../ui';
import { RecordChangeDialog } from './RecordChangeDialog';
import { bomItems, makeEntry, makeSuggestion } from '../../../test-utils/partChangeFixtures';
import { comboBoxOptions, openComboBox, selectComboBoxOption } from '../../../test-utils/comboBox';
import type { PartChangeKind } from '../../../types/partChange';

jest.mock('../../../services/api', () => ({
  __esModule: true,
  default: {
    createPartChangeEntry: jest.fn(),
    getWorkOrders: jest.fn(),
  },
}));

jest.mock('../../../utils/centralTime', () => ({
  ...jest.requireActual('../../../utils/centralTime'),
  getCentralTodayISODate: () => '2026-12-10',
}));

const mockApi = api as jest.Mocked<typeof api>;
const part = { id: 7, part_number: 'TU-1000-A', revision: '0' };

const renderDialog = (kind: PartChangeKind, initialBomItemId: number | null = null) => {
  const onSaved = jest.fn();
  const onClose = jest.fn();
  render(
    <ToastProvider>
      <RecordChangeDialog
        open
        kind={kind}
        part={part}
        bomItems={bomItems}
        initialBomItemId={initialBomItemId}
        onClose={onClose}
        onSaved={onSaved}
      />
    </ToastProvider>
  );
  return { onSaved, onClose };
};

const waitForPicker = () =>
  waitFor(() => expect(screen.getByRole('combobox', { name: /^work order/i })).not.toBeDisabled());

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getWorkOrders.mockResolvedValue([
    { id: 31, work_order_number: 'WO-0031', part_id: 7, unit_number: 'U-101', status: 'complete' },
  ]);
});

afterEach(() => jest.restoreAllMocks());

describe('RecordChangeDialog', () => {
  it('records an engineering change on a BOM item with the date and scope', async () => {
    mockApi.createPartChangeEntry.mockResolvedValue(makeEntry());
    const { onSaved } = renderDialog('engineering_change');
    await waitForPicker();
    const item = screen.getByRole('combobox', { name: /^item/i });
    openComboBox(item);
    expect(comboBoxOptions(item).map(option => option.textContent)).toEqual(
      expect.arrayContaining([expect.stringContaining('7-1 — TU-1000-A-7-1')])
    );
    selectComboBoxOption(item, /7-1 — TU-1000-A-7-1/);
    fireEvent.change(screen.getByRole('textbox', { name: /^summary/i }), { target: { value: 'Widen slot' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^what changed/i }), {
      target: { value: 'Customer 0.50; Werco 0.56' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^record change$/i }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockApi.createPartChangeEntry).toHaveBeenCalledWith({
      part_id: 7,
      kind: 'engineering_change',
      title: 'Widen slot',
      description: 'Customer 0.50; Werco 0.56',
      bom_item_id: 701,
      work_order_id: null,
      unit_number: null,
      scope: 'all_units',
      occurred_on: '2026-12-10',
    });
  });

  it('a this-unit-only change cannot be sent without a unit #', async () => {
    mockApi.createPartChangeEntry.mockResolvedValue(makeEntry({ scope: 'this_unit_only', unit_number: 'U-101' }));
    renderDialog('engineering_change', 702);
    await waitForPicker();
    fireEvent.change(screen.getByRole('textbox', { name: /^summary/i }), { target: { value: 'One-off' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^what changed/i }), { target: { value: 'Shim added' } });
    fireEvent.change(screen.getByRole('combobox', { name: /applies to/i }), { target: { value: 'this_unit_only' } });
    const submit = screen.getByRole('button', { name: /^record change$/i });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByRole('textbox', { name: /^unit #/i }), { target: { value: 'U-101' } });
    expect(submit).not.toBeDisabled();
    fireEvent.click(submit);
    await waitFor(() => expect(mockApi.createPartChangeEntry).toHaveBeenCalled());
    expect(mockApi.createPartChangeEntry.mock.calls[0][0]).toMatchObject({
      bom_item_id: 702,
      scope: 'this_unit_only',
      unit_number: 'U-101',
    });
  });

  it('a suggestion sends no scope or date of its own', async () => {
    mockApi.createPartChangeEntry.mockResolvedValue(makeSuggestion());
    const { onSaved } = renderDialog('floor_suggestion');
    await waitForPicker();
    expect(screen.queryByRole('combobox', { name: /applies to/i })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox', { name: /^summary/i }), { target: { value: 'Relief cut' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^what should change/i }), { target: { value: 'Hard to bend' } });
    fireEvent.click(screen.getByRole('button', { name: /send suggestion/i }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockApi.createPartChangeEntry.mock.calls[0][0]).toMatchObject({
      kind: 'floor_suggestion',
      scope: 'all_units',
      occurred_on: null,
      bom_item_id: null,
    });
  });

  it('shows the server detail on a refusal and keeps the typed values', async () => {
    mockApi.createPartChangeEntry.mockRejectedValue({
      response: { status: 403, data: { detail: 'API tokens cannot write the part change log.' } },
    });
    const { onSaved } = renderDialog('engineering_change');
    await waitForPicker();
    fireEvent.change(screen.getByRole('textbox', { name: /^summary/i }), { target: { value: 'Widen slot' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^what changed/i }), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('button', { name: /^record change$/i }));
    expect(await screen.findByText('API tokens cannot write the part change log.')).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: /^summary/i })).toHaveValue('Widen slot');
  });

  it('asks before discarding typed text, and closes clean when nothing was typed', async () => {
    const confirm = jest.spyOn(window, 'confirm').mockReturnValue(false);
    const { onClose } = renderDialog('floor_suggestion');
    await waitForPicker();
    fireEvent.click(screen.getByRole('button', { name: /cancel/i }));
    expect(confirm).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.change(screen.getByRole('textbox', { name: /^summary/i }), { target: { value: 'Half typed' } });
    fireEvent.click(screen.getByRole('button', { name: /cancel/i }));
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
