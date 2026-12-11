/**
 * RecordChangeDialog — the two creates behind POST /part-change-log: an engineering change and a
 * floor suggestion. Non-optimistic; a dirty form asks before it is discarded.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import api from '../../../services/api';
import { ToastProvider } from '../../ui';
import { RecordChangeDialog, newChangeRequestKey } from './RecordChangeDialog';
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
const REQUEST_KEY_PATTERN = /^[A-Za-z0-9_-]{8,80}$/;
const KEYS = ['11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222'] as const;
const BADGE_ONLY_DETAIL = 'Sign in with your PIN or password to do this.';

const renderDialog = (kind: PartChangeKind, initialBomItemId: number | null = null) => {
  const onSaved = jest.fn();
  const onClose = jest.fn();
  const element = (open: boolean) => (
    <ToastProvider>
      <RecordChangeDialog
        open={open}
        kind={kind}
        part={part}
        bomItems={bomItems}
        initialBomItemId={initialBomItemId}
        onClose={onClose}
        onSaved={onSaved}
      />
    </ToastProvider>
  );
  const { rerender } = render(element(true));
  return { onSaved, onClose, setOpen: (open: boolean) => rerender(element(open)) };
};

const fillEngineeringChange = () => {
  fireEvent.change(screen.getByRole('textbox', { name: /^summary/i }), { target: { value: 'Widen slot' } });
  fireEvent.change(screen.getByRole('textbox', { name: /^what changed/i }), { target: { value: 'x' } });
};

const sentKeys = () => mockApi.createPartChangeEntry.mock.calls.map(([payload]) => payload.request_key);

const waitForPicker = () =>
  waitFor(() => expect(screen.getByRole('combobox', { name: /^work order/i })).not.toBeDisabled());

let uuidCalls = 0;

beforeEach(() => {
  jest.clearAllMocks();
  uuidCalls = 0;
  jest
    .spyOn(globalThis.crypto, 'randomUUID')
    .mockImplementation(() => KEYS[Math.min(uuidCalls++, KEYS.length - 1)]);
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
      request_key: KEYS[0],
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

  it('keeps one request_key across retries, so a lost response cannot record twice', async () => {
    mockApi.createPartChangeEntry
      .mockRejectedValueOnce(new Error('Network Error'))
      .mockResolvedValueOnce(makeEntry());
    const { onSaved } = renderDialog('engineering_change');
    await waitForPicker();
    fillEngineeringChange();
    const submit = screen.getByRole('button', { name: /^record change$/i });
    fireEvent.click(submit);
    expect(await screen.findByText('Could not record the change.')).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
    fireEvent.click(submit);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(sentKeys()).toEqual([KEYS[0], KEYS[0]]);
  });

  it('mints a new request_key each time the dialog opens', async () => {
    mockApi.createPartChangeEntry.mockResolvedValue(makeSuggestion());
    const { setOpen, onSaved } = renderDialog('floor_suggestion');
    await waitForPicker();
    fireEvent.change(screen.getByRole('textbox', { name: /^summary/i }), { target: { value: 'Relief cut' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^what should change/i }), { target: { value: 'Hard to bend' } });
    fireEvent.click(screen.getByRole('button', { name: /send suggestion/i }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));

    setOpen(false);
    setOpen(true);
    await waitForPicker();
    fireEvent.change(screen.getByRole('textbox', { name: /^summary/i }), { target: { value: 'Second idea' } });
    fireEvent.change(screen.getByRole('textbox', { name: /^what should change/i }), { target: { value: 'Also this' } });
    fireEvent.click(screen.getByRole('button', { name: /send suggestion/i }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(2));
    expect(sentKeys()).toEqual([KEYS[0], KEYS[1]]);
  });

  it('a badge-only session is told the server\'s words and the dialog stays open', async () => {
    mockApi.createPartChangeEntry.mockRejectedValue({ response: { status: 403, data: { detail: BADGE_ONLY_DETAIL } } });
    const { onSaved, onClose } = renderDialog('engineering_change');
    await waitForPicker();
    fillEngineeringChange();
    fireEvent.click(screen.getByRole('button', { name: /^record change$/i }));
    expect(await screen.findByText(BADGE_ONLY_DETAIL)).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: /record engineering change/i })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: /^summary/i })).toHaveValue('Widen slot');
  });
});

describe('newChangeRequestKey', () => {
  it('falls back to a key the server accepts when randomUUID is unavailable', () => {
    jest.spyOn(globalThis.crypto, 'randomUUID').mockImplementation(() => '' as ReturnType<Crypto['randomUUID']>);
    const key = newChangeRequestKey();
    expect(key).toMatch(REQUEST_KEY_PATTERN);
    expect(key.startsWith('change-')).toBe(true);
  });

  it('a UUID matches the server pattern', () => {
    expect(newChangeRequestKey()).toBe(KEYS[0]);
    expect(KEYS[0]).toMatch(REQUEST_KEY_PATTERN);
  });
});
