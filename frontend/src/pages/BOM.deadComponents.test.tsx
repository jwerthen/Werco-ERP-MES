/**
 * BOM page — dead component lines (Unit Change Log PR 12b).
 *
 * A line whose component part is soft-deleted, inactive, or not in this company is flagged on
 * every view of the BOM page: a chip on the single-level and multi-level rows, a count on the
 * catalog row, and a banner over the table. The server's release 409 names the lines; the page
 * shows it verbatim and changes nothing.
 *
 * Fictitious data only: ZZ-100-TEST-A (assembly), ZZ-201-TEST-C / ZZ-202-TEST-D / ZZ-203-TEST-E.
 */

import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import BOMPage from './BOM';
import { ToastProvider } from '../components/ui';
import api from '../services/api';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getBOMs: jest.fn(),
    getParts: jest.fn(),
    getBOM: jest.fn(),
    explodeBOM: jest.fn(),
    releaseBOM: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const part = (id: number, part_number: string, flags: { is_deleted?: boolean; is_active?: boolean } = {}) => ({
  id,
  part_number,
  name: `${part_number} name`,
  revision: '0',
  part_type: 'purchased',
  ...flags,
});

const line = (id: number, component_part: ReturnType<typeof part> | null) => ({
  id,
  bom_id: 5,
  component_part_id: id + 100,
  item_number: id * 10,
  quantity: 1,
  item_type: 'buy',
  line_type: 'component',
  unit_of_measure: 'each',
  scrap_factor: 0,
  lead_time_offset: 0,
  is_optional: false,
  is_alternate: false,
  component_part,
});

const DRAFT = {
  id: 5,
  part_id: 1,
  revision: '1',
  bom_type: 'standard',
  status: 'draft',
  is_active: false,
  part: { id: 1, part_number: 'ZZ-100-TEST-A', name: 'ZZ assembly', revision: '1', part_type: 'assembly' },
  items: [
    line(1, part(201, 'ZZ-201-TEST-C', { is_deleted: false, is_active: true })),
    line(2, part(202, 'ZZ-202-TEST-D', { is_deleted: true, is_active: false })),
    line(3, part(203, 'ZZ-203-TEST-E', { is_deleted: false, is_active: false })),
    // A line whose part is in another company: the API renders `component_part: null`.
    line(4, null),
  ],
};

/** The server's exact text (bom_revision_service.dead_component_detail via release_bom). */
const RELEASE_409 =
  'BOM rev 1 cannot be released: line 20 (ZZ-202-TEST-D) is a deleted part; line 30 (ZZ-203-TEST-E) is an ' +
  'inactive part; line 40 names a part that is not in this company. Replace or remove these lines (or ' +
  'reactivate the part) first.';

const renderBOM = () =>
  render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/bom?id=5']}>
        <BOMPage />
      </MemoryRouter>
    </ToastProvider>
  );

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getBOMs.mockResolvedValue([DRAFT] as never);
  mockApi.getParts.mockResolvedValue([]);
  mockApi.getBOM.mockResolvedValue(DRAFT as never);
});

describe('BOM page: dead component lines', () => {
  it('counts dead lines on the catalog row, banners the table and chips each dead line', async () => {
    renderBOM();

    expect(await screen.findByTestId('bom-dead-count-5')).toHaveTextContent('3 lines to replace');
    const banner = await screen.findByTestId('dead-component-banner');
    expect(banner).toHaveAttribute('role', 'note');
    expect(banner).toHaveTextContent('3 lines name a deleted, inactive or out-of-company part');
    expect(banner).toHaveTextContent(/before this BOM can be released or activated/);

    const chips = screen.getAllByTestId('dead-component-chip');
    expect(chips.map(chip => [chip.getAttribute('data-reason'), chip.textContent])).toEqual([
      ['deleted', 'Deleted part'],
      ['inactive', 'Inactive part'],
      ['not_in_company', 'Part not in this company'],
    ]);
    // The live line carries no chip.
    const liveRow = screen.getByText('ZZ-201-TEST-C').closest('tr')!;
    expect(within(liveRow).queryByTestId('dead-component-chip')).toBeNull();
  });

  it('renders nothing when the API predates the flags', async () => {
    const legacy = {
      ...DRAFT,
      items: [line(1, { id: 201, part_number: 'ZZ-201-TEST-C', name: 'c', revision: '0', part_type: 'purchased' })],
    };
    mockApi.getBOMs.mockResolvedValue([legacy] as never);
    mockApi.getBOM.mockResolvedValue(legacy as never);
    renderBOM();

    await screen.findAllByText('ZZ-201-TEST-C');
    expect(screen.queryByTestId('dead-component-banner')).toBeNull();
    expect(screen.queryByTestId('dead-component-chip')).toBeNull();
    expect(screen.queryByTestId('bom-dead-count-5')).toBeNull();
  });

  it('chips the multi-level rows too', async () => {
    mockApi.explodeBOM.mockResolvedValue({
      bom_id: 5,
      part_id: 1,
      part_number: 'ZZ-100-TEST-A',
      part_name: 'ZZ assembly',
      revision: '1',
      total_levels: 1,
      items: [
        { ...line(2, part(202, 'ZZ-202-TEST-D', { is_deleted: true, is_active: false })), children: [], level: 0, extended_quantity: 1 },
      ],
    } as never);
    renderBOM();

    fireEvent.click(await screen.findByRole('button', { name: 'Multi-Level' }));
    await waitFor(() => expect(mockApi.explodeBOM).toHaveBeenCalledWith(5));
    await waitFor(() =>
      expect(screen.getAllByTestId('dead-component-chip').map(chip => chip.getAttribute('data-reason'))).toEqual([
        'deleted',
      ])
    );
  });

  it('shows the release 409 verbatim and leaves the BOM a draft', async () => {
    mockApi.releaseBOM.mockRejectedValue({ response: { status: 409, data: { detail: RELEASE_409 } } });
    renderBOM();

    fireEvent.click(await screen.findByRole('button', { name: 'Release' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(RELEASE_409);
    // Not reloaded as released: the only getBOM is the initial selection read.
    expect(mockApi.getBOM).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Release' })).toBeInTheDocument();
  });
});
