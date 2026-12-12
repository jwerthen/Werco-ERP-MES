/**
 * Related → Same as (Unit Change Log PR 10a): the group list with Inactive / Deleted chips, Link
 * with a required reason, Unlink, and the candidates as hints. Server-gated, so non-optimistic:
 * nothing changes until the server answers, a refusal is shown verbatim, and the group is re-read
 * only on success. Fictitious data only.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../../../services/api';
import { ToastProvider } from '../../ui';
import { SameAsSection } from './SameAsSection';
import type { Part, User } from '../../../types';
import type { PartSameAsCandidateList, PartSameAsMember, PartSameAsRead } from '../../../types/partSameAs';

jest.mock('../../../services/api', () => ({
  __esModule: true,
  default: {
    getPartSameAs: jest.fn(),
    getPartSameAsCandidates: jest.fn(),
    linkPartSameAs: jest.fn(),
    unlinkPartSameAs: jest.fn(),
    getParts: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const part: Pick<Part, 'id' | 'part_number'> = { id: 21, part_number: 'TU-1000-A-29-2' };

const manager = { id: 1, role: 'manager', is_superuser: false, is_active: true } as User;
const supervisor = { id: 2, role: 'supervisor', is_superuser: false, is_active: true } as User;
const granted = {
  id: 3,
  role: 'operator',
  is_superuser: false,
  is_active: true,
  engineering_authorized: true,
} as User;

const member = (overrides: Partial<PartSameAsMember>): PartSameAsMember => ({
  member_id: 1,
  part_id: 21,
  part_number: 'TU-1000-A-29-2',
  revision: 'A',
  name: 'Gusset',
  part_type: 'manufactured',
  customer_id: 5,
  customer_name: 'Test Customer',
  is_active: true,
  is_deleted: false,
  units: [{ part_id: 100, part_number: 'ZZ-100-TEST-A' }],
  reason: 'Same DXF, rev 2 drawing',
  added_by: 1,
  added_by_name: 'Test Engineer',
  added_at: '2026-12-11T15:00:00Z',
  ...overrides,
});

const grouped = (members: PartSameAsMember[], version = 2): PartSameAsRead => ({
  part_id: 21,
  group: {
    id: 9,
    version,
    created_by: 1,
    created_by_name: 'Test Engineer',
    created_at: '2026-12-11T15:00:00Z',
    updated_at: '2026-12-11T15:00:00Z',
    members,
  },
});

const threeMembers = [
  member({}),
  member({
    member_id: 2,
    part_id: 22,
    part_number: 'TU-2000-B-31-2',
    is_active: false,
    units: [{ part_id: 200, part_number: 'ZZ-200-TEST-B' }],
  }),
  member({ member_id: 3, part_id: 23, part_number: 'TU-3000-C-29-2', is_deleted: true, is_active: false }),
];

const candidates: PartSameAsCandidateList = {
  part_id: 21,
  items: [
    {
      part_id: 22,
      part_number: 'TU-2000-B-31-2',
      revision: 'A',
      name: 'Gusset',
      customer_name: 'Test Customer',
      units: [{ part_id: 200, part_number: 'ZZ-200-TEST-B' }],
      signals: ['customer', 'name', 'find_number'],
      matching_find_numbers: ['29-2'],
      same_as_group_id: null,
      same_as_group_version: null,
    },
    {
      part_id: 24,
      part_number: 'TU-4000-D-29-2',
      name: 'Gusset',
      signals: ['name'],
      same_as_group_id: 12,
      same_as_group_version: 4,
    },
  ],
  total: 2,
  truncated: false,
  limit: 25,
  blocked_reason: null,
};

const renderSection = (user: User | null = manager, onChanged = jest.fn()) => {
  render(
    <ToastProvider>
      <MemoryRouter>
        <SameAsSection part={part} user={user} canOpenParts onChanged={onChanged} />
      </MemoryRouter>
    </ToastProvider>
  );
  return onChanged;
};

const reasonField = () => screen.getByLabelText(/^Reason/);

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getPartSameAsCandidates.mockResolvedValue(candidates);
  mockedApi.getParts.mockResolvedValue([]);
});

describe('SameAsSection', () => {
  it('lists every member with its unit, reason and Inactive / Deleted chips', async () => {
    mockedApi.getPartSameAs.mockResolvedValue(grouped(threeMembers));
    renderSection();
    expect((await screen.findAllByText('TU-3000-C-29-2')).length).toBeGreaterThan(0);
    expect(mockedApi.getPartSameAs).toHaveBeenCalledWith(21);
    expect(screen.getAllByText('This part').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Inactive').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Deleted').length).toBeGreaterThan(0);
    expect(screen.getAllByText('ZZ-200-TEST-B').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Same DXF, rev 2 drawing').length).toBeGreaterThan(0);
    // A sibling links to its own Related tab; the part on screen does not link to itself.
    expect(screen.getAllByRole('link', { name: 'TU-2000-B-31-2' })[0]).toHaveAttribute('href', '/parts/22?tab=related');
    expect(screen.queryByRole('link', { name: 'TU-1000-A-29-2' })).not.toBeInTheDocument();
  });

  it('shows the empty state when the part is in no group', async () => {
    mockedApi.getPartSameAs.mockResolvedValue({ part_id: 21, group: null });
    renderSection();
    expect((await screen.findAllByText('Not linked to any part')).length).toBeGreaterThan(0);
  });

  it('hides Link and Unlink without engineering access', async () => {
    mockedApi.getPartSameAs.mockResolvedValue(grouped(threeMembers));
    renderSection(supervisor);
    await screen.findAllByText('TU-2000-B-31-2');
    expect(screen.queryByRole('button', { name: /link same-as part/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^unlink/i })).not.toBeInTheDocument();
  });

  it('offers Link and Unlink to an Engineering grant holder', async () => {
    mockedApi.getPartSameAs.mockResolvedValue(grouped(threeMembers));
    renderSection(granted);
    expect(await screen.findByRole('button', { name: /link same-as part/i })).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Unlink TU-2000-B-31-2' }).length).toBeGreaterThan(0);
  });

  it('lists candidates as hints with nothing pre-selected, and requires a choice and a reason', async () => {
    mockedApi.getPartSameAs.mockResolvedValue({ part_id: 21, group: null });
    renderSection();
    fireEvent.click(await screen.findByRole('button', { name: /link same-as part/i }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('TU-4000-D-29-2');
    expect(mockedApi.getPartSameAsCandidates).toHaveBeenCalledWith(21, { limit: 25 });
    expect(within(dialog).getByText('Same find # 29-2')).toBeInTheDocument();
    expect(within(dialog).getByText('Already in group #12')).toBeInTheDocument();
    within(dialog)
      .getAllByRole('radio')
      .forEach(radio => expect(radio).not.toBeChecked());

    const submit = within(dialog).getByTestId('same-as-link-submit');
    expect(submit).toBeDisabled();
    fireEvent.click(within(dialog).getByRole('radio', { name: /TU-2000-B-31-2/ }));
    expect(submit).toBeDisabled();
    fireEvent.change(reasonField(), { target: { value: '   ' } });
    expect(submit).toBeDisabled();
    fireEvent.change(reasonField(), { target: { value: 'Same DXF, rev 2 drawing' } });
    expect(submit).toBeEnabled();
    expect(mockedApi.linkPartSameAs).not.toHaveBeenCalled();
  });

  it('links on success with the server group, the trimmed reason and no version when ungrouped', async () => {
    mockedApi.getPartSameAs.mockResolvedValue({ part_id: 21, group: null });
    mockedApi.linkPartSameAs.mockResolvedValue(
      grouped([member({}), member({ member_id: 2, part_id: 22, part_number: 'TU-2000-B-31-2' })], 1)
    );
    const onChanged = renderSection();
    fireEvent.click(await screen.findByRole('button', { name: /link same-as part/i }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(await within(dialog).findByRole('radio', { name: /TU-2000-B-31-2/ }));
    fireEvent.change(reasonField(), { target: { value: '  Same DXF, rev 2 drawing  ' } });
    fireEvent.click(within(dialog).getByTestId('same-as-link-submit'));
    await waitFor(() =>
      expect(mockedApi.linkPartSameAs).toHaveBeenCalledWith(21, {
        other_part_id: 22,
        reason: 'Same DXF, rev 2 drawing',
      })
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getAllByRole('link', { name: 'TU-2000-B-31-2' }).length).toBeGreaterThan(0);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("sends the candidate's group version when joining its group", async () => {
    mockedApi.getPartSameAs.mockResolvedValue({ part_id: 21, group: null });
    mockedApi.linkPartSameAs.mockResolvedValue(grouped([member({})], 5));
    renderSection();
    fireEvent.click(await screen.findByRole('button', { name: /link same-as part/i }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(await within(dialog).findByRole('radio', { name: /TU-4000-D-29-2/ }));
    fireEvent.change(reasonField(), { target: { value: 'Same DXF' } });
    fireEvent.click(within(dialog).getByTestId('same-as-link-submit'));
    await waitFor(() =>
      expect(mockedApi.linkPartSameAs).toHaveBeenCalledWith(21, {
        other_part_id: 24,
        reason: 'Same DXF',
        expected_group_version: 4,
      })
    );
  });

  it("sends this part's group version when it is already grouped", async () => {
    mockedApi.getPartSameAs.mockResolvedValue(grouped([member({}), member({ member_id: 2, part_id: 22 })], 7));
    mockedApi.linkPartSameAs.mockResolvedValue(grouped([member({})], 8));
    renderSection();
    fireEvent.click(await screen.findByRole('button', { name: /link same-as part/i }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(await within(dialog).findByRole('radio', { name: /TU-4000-D-29-2/ }));
    fireEvent.change(reasonField(), { target: { value: 'Same DXF' } });
    fireEvent.click(within(dialog).getByTestId('same-as-link-submit'));
    await waitFor(() =>
      expect(mockedApi.linkPartSameAs).toHaveBeenCalledWith(
        21,
        expect.objectContaining({ other_part_id: 24, expected_group_version: 7 })
      )
    );
  });

  it('shows a 409 verbatim, keeps the dialog and the reason, and does not re-read', async () => {
    mockedApi.getPartSameAs.mockResolvedValue({ part_id: 21, group: null });
    const detail =
      'Parts TU-1000-A-29-2 and TU-2000-B-31-2 belong to different customers, so they cannot be the same item.';
    mockedApi.linkPartSameAs.mockRejectedValue({ response: { status: 409, data: { detail } } });
    const onChanged = renderSection();
    fireEvent.click(await screen.findByRole('button', { name: /link same-as part/i }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(await within(dialog).findByRole('radio', { name: /TU-2000-B-31-2/ }));
    fireEvent.change(reasonField(), { target: { value: 'Same DXF' } });
    fireEvent.click(within(dialog).getByTestId('same-as-link-submit'));
    expect(await within(dialog).findByTestId('same-as-link-error')).toHaveTextContent(detail);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(reasonField()).toHaveValue('Same DXF');
    expect(mockedApi.getPartSameAs).toHaveBeenCalledTimes(1);
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("shows the server's blocked reason instead of candidates", async () => {
    mockedApi.getPartSameAs.mockResolvedValue({ part_id: 21, group: null });
    mockedApi.getPartSameAsCandidates.mockResolvedValue({
      part_id: 21,
      items: [],
      total: 0,
      truncated: false,
      limit: 25,
      blocked_reason: 'Part TU-1000-A-29-2 is inactive. Activate it before linking it as the same item.',
    });
    renderSection();
    fireEvent.click(await screen.findByRole('button', { name: /link same-as part/i }));
    expect(await screen.findByTestId('same-as-blocked')).toHaveTextContent(/is inactive/);
    expect(screen.queryAllByRole('radio')).toHaveLength(0);
    expect(screen.getByTestId('same-as-link-submit')).toBeDisabled();
  });

  it('can pick a part found by search', async () => {
    mockedApi.getPartSameAs.mockResolvedValue({ part_id: 21, group: null });
    mockedApi.getPartSameAsCandidates.mockResolvedValue({ ...candidates, items: [], total: 0 });
    mockedApi.getParts.mockResolvedValue([
      { id: 21, part_number: 'TU-1000-A-29-2', name: 'Gusset' } as Part,
      { id: 30, part_number: 'TU-5000-E-12', name: 'Plate' } as Part,
    ]);
    mockedApi.linkPartSameAs.mockResolvedValue(grouped([member({})], 1));
    renderSection();
    fireEvent.click(await screen.findByRole('button', { name: /link same-as part/i }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('same-as-no-candidates');
    fireEvent.change(within(dialog).getByLabelText('Search all manufactured parts'), {
      target: { value: 'TU-5000' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Search' }));
    await waitFor(() =>
      expect(mockedApi.getParts).toHaveBeenCalledWith({
        search: 'TU-5000',
        part_type: 'manufactured',
        active_only: true,
        limit: 20,
      })
    );
    // The part on screen is never offered.
    expect(within(dialog).queryByRole('radio', { name: /TU-1000-A-29-2/ })).not.toBeInTheDocument();
    fireEvent.click(await within(dialog).findByRole('radio', { name: /TU-5000-E-12/ }));
    fireEvent.change(reasonField(), { target: { value: 'Same DXF' } });
    fireEvent.click(within(dialog).getByTestId('same-as-link-submit'));
    await waitFor(() =>
      expect(mockedApi.linkPartSameAs).toHaveBeenCalledWith(21, { other_part_id: 30, reason: 'Same DXF' })
    );
  });

  it("reads a searched part's group at submit and sends its version", async () => {
    mockedApi.getPartSameAs.mockImplementation(async (id: number) =>
      id === 30
        ? { ...grouped([member({ part_id: 30, part_number: 'TU-5000-E-12' })], 9), part_id: 30 }
        : { part_id: id, group: null }
    );
    mockedApi.getPartSameAsCandidates.mockResolvedValue({ ...candidates, items: [], total: 0 });
    mockedApi.getParts.mockResolvedValue([{ id: 30, part_number: 'TU-5000-E-12', name: 'Plate' } as Part]);
    mockedApi.linkPartSameAs.mockResolvedValue(grouped([member({})], 10));
    renderSection();
    fireEvent.click(await screen.findByRole('button', { name: /link same-as part/i }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('same-as-no-candidates');
    fireEvent.change(within(dialog).getByLabelText('Search all manufactured parts'), {
      target: { value: 'TU-5000' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Search' }));
    fireEvent.click(await within(dialog).findByRole('radio', { name: /TU-5000-E-12/ }));
    fireEvent.change(reasonField(), { target: { value: 'Same DXF' } });
    fireEvent.click(within(dialog).getByTestId('same-as-link-submit'));
    await waitFor(() =>
      expect(mockedApi.linkPartSameAs).toHaveBeenCalledWith(21, {
        other_part_id: 30,
        reason: 'Same DXF',
        expected_group_version: 9,
      })
    );
    expect(mockedApi.getPartSameAs).toHaveBeenCalledWith(30);
  });

  it('unlinks a member with a reason and the group version, then re-reads the group', async () => {
    mockedApi.getPartSameAs
      .mockResolvedValueOnce(grouped(threeMembers, 6))
      .mockResolvedValueOnce(grouped([threeMembers[0], threeMembers[2]], 7));
    mockedApi.unlinkPartSameAs.mockResolvedValue({ part_id: 22, group: null });
    const onChanged = renderSection();
    fireEvent.click((await screen.findAllByRole('button', { name: 'Unlink TU-2000-B-31-2' }))[0]);
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: 'Different hole pattern' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Unlink' }));
    await waitFor(() =>
      expect(mockedApi.unlinkPartSameAs).toHaveBeenCalledWith(22, {
        reason: 'Different hole pattern',
        expected_version: 6,
      })
    );
    await waitFor(() => expect(mockedApi.getPartSameAs).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryAllByText('TU-2000-B-31-2')).toHaveLength(0));
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it('keeps the unlink dialog open on a stale 409, shows the detail, and changes nothing', async () => {
    mockedApi.getPartSameAs.mockResolvedValue(grouped(threeMembers, 6));
    const detail = "This part's same-as group changed since you loaded it. Refresh and retry.";
    mockedApi.unlinkPartSameAs.mockRejectedValue({ response: { status: 409, data: { detail } } });
    const onChanged = renderSection();
    fireEvent.click((await screen.findAllByRole('button', { name: 'Unlink TU-2000-B-31-2' }))[0]);
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: 'Different hole pattern' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Unlink' }));
    expect(await screen.findByText(detail)).toBeInTheDocument();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(mockedApi.getPartSameAs).toHaveBeenCalledTimes(1);
    expect(screen.getAllByText('TU-2000-B-31-2').length).toBeGreaterThan(0);
    expect(onChanged).not.toHaveBeenCalled();
  });
  it('refuses a blank unlink reason without calling the server', async () => {
    mockedApi.getPartSameAs.mockResolvedValue(grouped(threeMembers, 6));
    renderSection();
    fireEvent.click((await screen.findAllByRole('button', { name: 'Unlink TU-2000-B-31-2' }))[0]);
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: '   ' } });
    const submit = within(dialog).getByRole('button', { name: 'Unlink' });
    fireEvent.click(submit);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(mockedApi.unlinkPartSameAs).not.toHaveBeenCalled();
  });
});
