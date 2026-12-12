/**
 * CarryToSameAsDialog (Unit Change Log PR 10b). Fictitious data only: units TU-1000-A / TU-2000-B /
 * TU-3000-C; same-as members TU-1000-A-29-2 (the source's component), TU-2000-B-31-2, TU-3000-C-29-2.
 *
 * Pins: every refusal reason is visible before the click, a unit is pre-selected only when exactly
 * one qualifies, the reason is required, the confirm step blocks dismissal while pending, a refusal
 * is shown verbatim and keeps the picks, and the toast is `success` only for a clean result.
 */
import React from 'react';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import api from '../../../services/api';
import { ToastProvider } from '../../ui';
import { CarryToSameAsDialog, carryResultToast, carryUnitOptions } from './CarryToSameAsDialog';
import { makeEntry } from '../../../test-utils/partChangeFixtures';
import type { PartChangeCarryOutcome, PartChangeCarryResult, PartChangeEntryDetail } from '../../../types/partChange';
import type { PartSameAsMember } from '../../../types/partSameAs';
import type { PartWhereUsedResponse, PartWhereUsedRow } from '../../../types/engineering';

jest.mock('../../../services/api', () => ({
  __esModule: true,
  default: {
    getPartWhereUsed: jest.fn(),
    carryPartChangeEntry: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const member = (part_id: number, part_number: string, extra: Partial<PartSameAsMember> = {}): PartSameAsMember => ({
  member_id: part_id,
  part_id,
  part_number,
  name: 'Gusset',
  part_type: 'manufactured',
  is_active: true,
  is_deleted: false,
  reason: 'Same drawing ZZ-100-TEST-A',
  added_by: 5,
  added_at: '2026-12-01T15:00:00Z',
  ...extra,
});

const row = (overrides: Partial<PartWhereUsedRow>): PartWhereUsedRow => ({
  bom_item_id: 1,
  bom_id: 1,
  bom_revision: 'A',
  bom_status: 'released',
  bom_is_active: true,
  parent_part_id: 20,
  parent_part_number: 'TU-2000-B',
  parent_part_name: 'Unit B',
  parent_part_revision: 'A',
  find_number: '31-2',
  item_number: 31,
  splice_group: null,
  sourcing: 'in_house',
  quantity: 1,
  unit_of_measure: 'EA',
  item_type: 'make',
  ...overrides,
});

const whereUsed = (part_id: number, used_in: PartWhereUsedRow[]): PartWhereUsedResponse => ({
  part_id,
  part_number: '',
  used_in,
});

const source = (overrides: Partial<PartChangeEntryDetail> = {}) =>
  makeEntry({
    id: 11,
    label: 'CL-0011',
    part_id: 10,
    part_number: 'TU-1000-A',
    component_part_id: 71,
    component_part_number: 'TU-1000-A-29-2',
    find_number: '29-2',
    version: 3,
    ...overrides,
  });

const members = [
  member(71, 'TU-1000-A-29-2'),
  member(81, 'TU-2000-B-31-2'),
  member(91, 'TU-3000-C-29-2'),
  member(95, 'TU-4000-D-29-2', { is_active: false }),
  member(96, 'TU-5000-E-29-2', { is_deleted: true }),
];

const renderDialog = (entry = source(), onDone = jest.fn(), onClose = jest.fn()) => {
  render(
    <ToastProvider>
      <CarryToSameAsDialog open entry={entry} memberPartId={71} members={members} onClose={onClose} onDone={onDone} />
    </ToastProvider>
  );
  return { onDone, onClose };
};

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getPartWhereUsed.mockImplementation(async partId => {
    if (partId === 81) return whereUsed(81, [row({})]);
    if (partId === 91)
      return whereUsed(91, [
        row({ parent_part_id: 30, parent_part_number: 'TU-3000-C', find_number: '29-2' }),
        row({ parent_part_id: 31, parent_part_number: 'TU-3100-C', find_number: '29-2' }),
      ]);
    return whereUsed(partId, []);
  });
});

describe('carryUnitOptions', () => {
  it('disables a unit whose active BOM does not list the part, one with no revision, and the source unit', () => {
    const options = carryUnitOptions(
      [
        row({ parent_part_id: 20, parent_part_number: 'TU-2000-B', bom_is_active: false }),
        row({ parent_part_id: 30, parent_part_number: 'TU-3000-C', parent_part_revision: '  ' }),
        row({ parent_part_id: 10, parent_part_number: 'TU-1000-A' }),
        row({ parent_part_id: 40, parent_part_number: 'TU-4000-D' }),
        // A second line on unit D's draft BOM does not undo its active one.
        row({ parent_part_id: 40, parent_part_number: 'TU-4000-D', bom_is_active: false }),
      ],
      10
    );
    expect(options.map(o => [o.part_number, o.blocked])).toEqual([
      ['TU-1000-A', 'the change was recorded on this unit'],
      ['TU-2000-B', 'its active BOM does not list this part'],
      ['TU-3000-C', 'the unit has no revision'],
      ['TU-4000-D', null],
    ]);
  });

  it('leaves an older API that omits bom_is_active to the server', () => {
    const legacy = row({});
    delete legacy.bom_is_active;
    expect(carryUnitOptions([legacy], null)[0].blocked).toBeNull();
  });
});

describe('carryResultToast', () => {
  const created = (extra: Partial<PartChangeCarryOutcome> = {}): PartChangeCarryOutcome => ({
    component_part_id: 81,
    component_part_number: 'TU-2000-B-31-2',
    unit_part_id: 20,
    unit_part_number: 'TU-2000-B',
    outcome: 'created',
    entry_id: 45,
    label: 'CL-0045',
    status: 'recorded',
    dropped_links: [],
    ambiguous_bom_line: false,
    verifiable_now: true,
    ...extra,
  });

  it('is success only when every target got a clean copy', () => {
    expect(carryResultToast({ label: 'CL-0011' }, [created()])).toEqual({
      type: 'success',
      message: 'CL-0011 carried to TU-2000-B-31-2 (CL-0045)',
    });
  });

  it.each([
    [{ verifiable_now: false }, /no open work order can verify it yet/],
    [{ dropped_links: ['eco_id'] }, /ECO not carried/],
    [{ ambiguous_bom_line: true }, /several lines/],
  ])('is a warning for a created copy with %p', (extra, text) => {
    const toast = carryResultToast({ label: 'CL-0011' }, [created(extra)]);
    expect(toast.type).toBe('warning');
    expect(toast.message).toMatch(text);
  });

  it('is a warning naming every skipped and already-carried target', () => {
    const toast = carryResultToast({ label: 'CL-0011' }, [
      created(),
      created({
        component_part_id: 91,
        component_part_number: 'TU-3000-C-29-2',
        outcome: 'already_carried',
        label: 'CL-0040',
        existing_unit_part_number: 'TU-3000-C',
      }),
      created({ component_part_id: 95, component_part_number: 'TU-4000-D-29-2', outcome: 'skipped_inactive' }),
    ]);
    expect(toast.type).toBe('warning');
    expect(toast.message).toMatch(/TU-3000-C-29-2 already has CL-0040 on TU-3000-C/);
    expect(toast.message).toMatch(/TU-4000-D-29-2 skipped \(inactive\)/);
  });
});

describe('CarryToSameAsDialog', () => {
  it('lists the other members and shows why each blocked one cannot be picked, before any click', async () => {
    renderDialog(
      source({
        carried_to: [
          {
            entry_id: 40,
            label: 'CL-0040',
            component_part_id: 91,
            component_part_number: 'TU-3000-C-29-2',
            unit_part_id: 30,
            unit_part_number: 'TU-3000-C',
            status: 'recorded',
          },
        ],
      })
    );
    const list = screen.getByTestId('carry-targets');
    // The source member itself is not a target.
    expect(within(list).queryByText('TU-1000-A-29-2')).not.toBeInTheDocument();
    expect(screen.getByLabelText('TU-3000-C-29-2')).toBeDisabled();
    expect(
      within(screen.getByTestId('carry-target-91')).getByText(/Already carried \(CL-0040, recorded on TU-3000-C\)/)
    ).toBeInTheDocument();
    expect(screen.getByLabelText('TU-4000-D-29-2')).toBeDisabled();
    expect(
      within(screen.getByTestId('carry-target-95')).getByText(/Inactive — it would be skipped/)
    ).toBeInTheDocument();
    expect(screen.getByLabelText('TU-5000-E-29-2')).toBeDisabled();
    expect(
      within(screen.getByTestId('carry-target-96')).getByText(/Deleted — it would be skipped/)
    ).toBeInTheDocument();
    // Blocked members are never looked up.
    await waitFor(() => expect(mockApi.getPartWhereUsed).toHaveBeenCalledWith(81));
    expect(mockApi.getPartWhereUsed).not.toHaveBeenCalledWith(91);
    expect(mockApi.getPartWhereUsed).not.toHaveBeenCalledWith(95);
  });

  it('notes a revision bump the source made, which no copy makes (owner Q11)', async () => {
    renderDialog(source({ component_part_revision_id: 5, component_revision: 'C' }));
    expect(screen.getByTestId('carry-bump-note')).toHaveTextContent(
      'CL-0011 also moved TU-1000-A-29-2 to rev C. The parts you carry it to stay at their own revisions'
    );
    await waitFor(() => expect(mockApi.getPartWhereUsed).toHaveBeenCalledWith(81));
  });

  it('shows no bump note when the source bumped nothing', async () => {
    renderDialog(source({ component_revision: 'B' }));
    expect(screen.queryByTestId('carry-bump-note')).not.toBeInTheDocument();
    await waitFor(() => expect(mockApi.getPartWhereUsed).toHaveBeenCalledWith(81));
  });

  it('disables a member no unit active BOM lists (owner Q3)', async () => {
    mockApi.getPartWhereUsed.mockImplementation(async partId =>
      whereUsed(partId, [row({ parent_part_id: 30, parent_part_number: 'TU-3000-C', bom_is_active: false })])
    );
    renderDialog();
    const target = screen.getByTestId('carry-target-81');
    expect(await within(target).findByText(/No unit's active BOM lists this part/)).toBeInTheDocument();
    expect(screen.getByLabelText('TU-2000-B-31-2')).toBeDisabled();
  });

  it('pre-selects the only qualifying unit, never one of several', async () => {
    renderDialog();
    const single = (await screen.findByLabelText('Record on unit', {
      selector: '#carry-unit-81',
    })) as HTMLSelectElement;
    await waitFor(() => expect(single.value).toBe('20'));
    const several = (await screen.findByLabelText('Record on unit', {
      selector: '#carry-unit-91',
    })) as HTMLSelectElement;
    expect(several.value).toBe('');
    expect(
      within(screen.getByTestId('carry-target-91')).getByText(/only the one you pick gets the copy/)
    ).toBeInTheDocument();
  });

  it('requires a reason and a unit for every picked member', async () => {
    renderDialog();
    await screen.findByLabelText('Record on unit', { selector: '#carry-unit-91' });
    const carry = screen.getByRole('button', { name: 'Carry…' });
    fireEvent.click(screen.getByLabelText('TU-2000-B-31-2'));
    expect(carry).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/reason/i), { target: { value: 'Same fit-up issue on unit B' } });
    expect(carry).toBeEnabled();
    fireEvent.click(screen.getByLabelText('TU-3000-C-29-2'));
    expect(carry).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Record on unit', { selector: '#carry-unit-91' }), {
      target: { value: '31' },
    });
    expect(carry).toBeEnabled();
  });

  const fillAndConfirm = async () => {
    await waitFor(() =>
      expect((screen.getByLabelText('Record on unit', { selector: '#carry-unit-81' }) as HTMLSelectElement).value).toBe(
        '20'
      )
    );
    fireEvent.click(screen.getByLabelText('TU-2000-B-31-2'));
    fireEvent.change(screen.getByLabelText(/reason/i), { target: { value: '  Same fit-up issue  ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Carry…' }));
    const confirm = await screen.findByRole('button', { name: 'Carry' });
    // The request settles inside act, so the toast and dialog updates it causes are wrapped.
    await act(async () => {
      fireEvent.click(confirm);
    });
  };

  it('sends the version, the trimmed reason and the picked unit, then hands back the server result', async () => {
    const result: PartChangeCarryResult = {
      source: source({ version: 3 }),
      outcomes: [
        {
          component_part_id: 81,
          component_part_number: 'TU-2000-B-31-2',
          unit_part_id: 20,
          unit_part_number: 'TU-2000-B',
          outcome: 'created',
          entry_id: 45,
          label: 'CL-0045',
          status: 'recorded',
          verifiable_now: true,
        },
      ],
    };
    mockApi.carryPartChangeEntry.mockResolvedValue(result);
    const { onDone } = renderDialog();
    await fillAndConfirm();
    await waitFor(() => expect(onDone).toHaveBeenCalledWith(result));
    expect(mockApi.carryPartChangeEntry).toHaveBeenCalledWith(11, {
      expected_version: 3,
      reason: 'Same fit-up issue',
      targets: [{ component_part_id: 81, unit_part_id: 20 }],
    });
    const toast = await screen.findByText('CL-0011 carried to TU-2000-B-31-2 (CL-0045)');
    expect(toast.closest('[role]')).toHaveAttribute('role', 'status');
  });

  it('shows a partial result as a warning toast', async () => {
    mockApi.carryPartChangeEntry.mockResolvedValue({
      source: source(),
      outcomes: [
        {
          component_part_id: 81,
          component_part_number: 'TU-2000-B-31-2',
          unit_part_id: 20,
          unit_part_number: 'TU-2000-B',
          outcome: 'created',
          entry_id: 45,
          label: 'CL-0045',
          status: 'recorded',
          verifiable_now: false,
        },
      ],
    });
    renderDialog();
    await fillAndConfirm();
    const toast = await screen.findByText(/no open work order can verify it yet/);
    expect(toast.closest('[role="alert"]')).not.toBeNull();
  });

  it('keeps everything and shows the refusal verbatim; the caller is not told to re-read', async () => {
    let reject: (reason: unknown) => void = () => {};
    mockApi.carryPartChangeEntry.mockReturnValue(
      new Promise((_resolve, rej) => {
        reject = rej;
      })
    );
    const { onDone, onClose } = renderDialog();
    await fillAndConfirm();
    // Pending: Cancel in the confirm step is disabled and Escape does not dismiss.
    // Both the form's Cancel and the confirm step's Cancel are disabled while the request runs.
    await waitFor(() => {
      const cancels = screen.getAllByRole('button', { name: 'Cancel' });
      expect(cancels).toHaveLength(2);
      cancels.forEach(button => expect(button).toBeDisabled());
    });
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
    reject({
      response: {
        status: 409,
        data: {
          detail: "TU-3000-C's active BOM does not list TU-2000-B-31-2. Pick the unit that builds TU-2000-B-31-2.",
        },
      },
    });
    expect(
      await screen.findByText(
        "TU-3000-C's active BOM does not list TU-2000-B-31-2. Pick the unit that builds TU-2000-B-31-2."
      )
    ).toBeInTheDocument();
    expect(onDone).not.toHaveBeenCalled();
    expect(screen.getByLabelText('TU-2000-B-31-2')).toBeChecked();
    expect(screen.getByLabelText(/reason/i)).toHaveValue('  Same fit-up issue  ');
  });
});
