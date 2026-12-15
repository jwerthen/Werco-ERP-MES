/**
 * Parts & Assemblies list — filter rail + BOM tree redesign.
 *
 * Covers the facet filters and their live counts, Top level vs Every part, Group by
 * Customer (A-Z, "No customer" last), in-place assembly expansion, bulk delete,
 * the header overflow menu's permission gating, and legacy device-filter migration.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
import { Part } from '../types';
import PartsNew from './PartsNew';
import { ToastProvider } from '../components/ui';

let mockRole = 'admin';

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: mockRole, is_superuser: false, is_active: true },
    isAuthenticated: true,
    isLoading: false,
  }),
}));

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    listWorkspaceRecords: jest.fn(),
    saveWorkspaceRecord: jest.fn(),
    listTeamWorkspaceRecords: jest.fn(),
    getParts: jest.fn(),
    getBOMs: jest.fn(),
    getCustomerNames: jest.fn(),
    createPart: jest.fn(),
    deletePart: jest.fn(),
    uploadDocument: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const part = (overrides: Partial<Part> & Pick<Part, 'id' | 'part_number'>): Part => ({
  version: 1,
  revision: 'A',
  name: `Name of ${overrides.part_number}`,
  part_type: 'manufactured',
  unit_of_measure: 'EA',
  standard_cost: 12.5,
  is_critical: false,
  requires_inspection: true,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  ...overrides,
});

const PARTS: Part[] = [
  part({ id: 1, part_number: 'ASM-100', part_type: 'assembly', customer_name: 'Customer B', is_critical: true }),
  part({ id: 2, part_number: 'MFG-200', customer_name: 'Customer A', standard_cost: 0 }),
  part({ id: 3, part_number: 'MFG-300', customer_name: 'Customer A', status: 'obsolete' }),
  part({ id: 4, part_number: 'MFG-400', status: 'pending_approval' }),
  part({ id: 5, part_number: 'CMP-500', customer_name: 'Customer C' }),
];

const renderParts = () =>
  render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/parts?view=all']}>
        <Routes>
          <Route path="/parts" element={<PartsNew />} />
          <Route path="/parts/:id" element={<div>part detail page</div>} />
          <Route path="/import-center" element={<div>import center page</div>} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );

const rail = () => screen.getByRole('complementary', { name: 'Part filters' });
const resultCount = () => screen.getByText(/^\d+ parts?$/, { selector: '[aria-live="polite"]' });
const tableRows = () =>
  within(screen.getByRole('table'))
    .getAllByRole('row')
    .slice(1)
    .map(row => row.textContent || '');

beforeEach(() => {
  mockRole = 'admin';
  jest.clearAllMocks();
  window.localStorage.clear();
  sessionStorage.clear();
  mockedApi.listWorkspaceRecords.mockResolvedValue([]);
  mockedApi.listTeamWorkspaceRecords.mockResolvedValue({ items: [], can_manage: true });
  mockedApi.getParts.mockResolvedValue(PARTS);
  mockedApi.getBOMs.mockResolvedValue([
    { part_id: 1, items: [{ id: 11, component_part_id: 5, quantity: 4, item_number: 1 }] },
  ] as any);
  mockedApi.getCustomerNames.mockResolvedValue([]);
});

describe('facet filters', () => {
  it('shows live counts and narrows the list by type, status and flags', async () => {
    renderParts();
    await screen.findByText('ASM-100');
    const r = within(rail());
    expect(resultCount()).toHaveTextContent('4 parts');
    expect(r.getByRole('checkbox', { name: 'Manufactured 3' })).not.toBeChecked();
    expect(r.getByRole('checkbox', { name: 'Assembly 1' })).toBeInTheDocument();
    expect(r.getByRole('checkbox', { name: 'Active 2' })).toBeInTheDocument();
    expect(r.getByRole('checkbox', { name: 'Not costed 1' })).toBeInTheDocument();

    fireEvent.click(r.getByRole('checkbox', { name: /^Manufactured/ }));
    expect(resultCount()).toHaveTextContent('3 parts');
    expect(screen.queryByText('ASM-100')).not.toBeInTheDocument();
    // Status counts now honor the Type selection; Type counts do not change.
    expect(r.getByRole('checkbox', { name: 'Active 1' })).toBeInTheDocument();
    expect(r.getByRole('checkbox', { name: 'Assembly 1' })).toBeInTheDocument();

    fireEvent.click(r.getByRole('checkbox', { name: /^Obsolete/ }));
    fireEvent.click(r.getByRole('checkbox', { name: /^Pending/ }));
    expect(resultCount()).toHaveTextContent('2 parts');
    expect(screen.getByText('MFG-300')).toBeInTheDocument();
    expect(screen.getByText('MFG-400')).toBeInTheDocument();

    // A chip per filter, each removable; Clear all resets everything.
    fireEvent.click(screen.getByRole('button', { name: 'Remove filter Status: Obsolete' }));
    expect(resultCount()).toHaveTextContent('1 part');
    fireEvent.click(screen.getByRole('button', { name: 'Clear all' }));
    expect(resultCount()).toHaveTextContent('4 parts');
    expect(r.getByRole('checkbox', { name: /^Manufactured/ })).not.toBeChecked();
    expect(mockedApi.getParts).toHaveBeenCalledTimes(1);
  });

  it('filters by the Critical and Not costed flags', async () => {
    renderParts();
    await screen.findByText('ASM-100');
    fireEvent.click(within(rail()).getByRole('checkbox', { name: /^Critical/ }));
    expect(tableRows().some(text => text.startsWith('ASM-100'))).toBe(true);
    expect(resultCount()).toHaveTextContent('1 part');
    fireEvent.click(within(rail()).getByRole('checkbox', { name: /^Critical/ }));
    fireEvent.click(within(rail()).getByRole('checkbox', { name: /^Not costed/ }));
    expect(resultCount()).toHaveTextContent('1 part');
    expect(screen.getByText('MFG-200')).toBeInTheDocument();
  });

  it('searches client-side across part number, name and customer', async () => {
    renderParts();
    await screen.findByText('ASM-100');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search parts' }), { target: { value: 'customer a' } });
    await waitFor(() => expect(resultCount()).toHaveTextContent('2 parts'));
    expect(screen.getByRole('button', { name: 'Remove filter Search: customer a' })).toBeInTheDocument();
    expect(mockedApi.getParts).toHaveBeenCalledTimes(1);
  });
});

describe('top level vs every part', () => {
  it('hides BOM components by default and lists them with Every part', async () => {
    renderParts();
    await screen.findByText('ASM-100');
    expect(screen.queryByText('CMP-500')).not.toBeInTheDocument();
    expect(within(rail()).getByRole('radio', { name: 'Top level only' })).toBeChecked();
    fireEvent.click(within(rail()).getByRole('radio', { name: 'Every part' }));
    expect(screen.getByText('CMP-500')).toBeInTheDocument();
    expect(resultCount()).toHaveTextContent('5 parts');
  });
});

describe('group by customer', () => {
  it('renders collapsible sections A-Z with No customer last', async () => {
    renderParts();
    await screen.findByText('ASM-100');
    fireEvent.click(within(rail()).getByRole('radio', { name: 'Customer' }));
    const headers = screen.getAllByRole('columnheader').filter(cell => cell.getAttribute('scope') === 'colgroup');
    expect(headers.map(cell => cell.textContent)).toEqual([
      'Customer A2 parts',
      'Customer B1 part',
      'No customer1 part',
    ]);
    expect(tableRows().map(text => text.slice(0, 7))).toEqual([
      'Custome',
      'MFG-200',
      'MFG-300',
      'Custome',
      'ASM-100',
      'No cust',
      'MFG-400',
    ]);
    const groupA = within(headers[0]).getByRole('button');
    expect(groupA).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(groupA);
    expect(groupA).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('MFG-200')).not.toBeInTheDocument();
  });

  it('select-all skips the parts in a collapsed customer section', async () => {
    renderParts();
    await screen.findByText('ASM-100');
    fireEvent.click(within(rail()).getByRole('radio', { name: 'Customer' }));
    fireEvent.click(screen.getByRole('button', { name: /^Customer A/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select all visible parts' }));
    // Customer A's two parts are hidden; only ASM-100 (Customer B) and MFG-400 are selected.
    expect(screen.getByText(/parts? selected$/).parentElement).toHaveTextContent('2 parts selected');
    expect(screen.getByRole('checkbox', { name: 'Select all visible parts' })).toBeChecked();
    // Re-expanding shows Customer A's unselected rows, so select-all is no longer complete.
    fireEvent.click(screen.getByRole('button', { name: /^Customer A/ }));
    expect(screen.getByRole('checkbox', { name: 'Select all visible parts' })).not.toBeChecked();
  });

  it('ignores a collapsed customer named "All" once grouping is turned off', async () => {
    mockedApi.getParts.mockResolvedValue([
      part({ id: 7, part_number: 'MFG-700', customer_name: 'All' }),
      part({ id: 8, part_number: 'MFG-800' }),
    ]);
    renderParts();
    await screen.findByText('MFG-700');
    fireEvent.click(within(rail()).getByRole('radio', { name: 'Customer' }));
    fireEvent.click(within(screen.getByRole('table')).getByRole('button', { name: /^All/ }));
    expect(screen.queryByText('MFG-700')).not.toBeInTheDocument();
    fireEvent.click(within(rail()).getByRole('radio', { name: 'None' }));
    expect(screen.getByText('MFG-700')).toBeInTheDocument();
    expect(screen.getByText('MFG-800')).toBeInTheDocument();
  });
});

describe('assembly expansion', () => {
  it('expands an assembly in place to its BOM components with quantity', async () => {
    renderParts();
    await screen.findByText('ASM-100');
    expect(screen.getByText('1 part')).toBeInTheDocument();
    const toggle = screen.getByRole('button', { name: 'Expand BOM for ASM-100' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(screen.getByRole('button', { name: 'Collapse BOM for ASM-100' })).toHaveAttribute('aria-expanded', 'true');
    const componentRow = screen.getByText('CMP-500').closest('tr')!;
    expect(componentRow).toHaveTextContent('× 4');
    // The component's full record is loaded, so its customer shows too.
    expect(componentRow).toHaveTextContent('Customer C');
    fireEvent.click(componentRow);
    expect(await screen.findByText('part detail page')).toBeInTheDocument();
  });

  it('opens a part when its row is clicked', async () => {
    renderParts();
    fireEvent.click((await screen.findByText('MFG-300')).closest('tr')!);
    expect(await screen.findByText('part detail page')).toBeInTheDocument();
  });
});

describe('bulk delete', () => {
  it('deletes the selected parts after confirmation; rows carry no trash icon', async () => {
    mockedApi.deletePart.mockResolvedValue(undefined as any);
    renderParts();
    await screen.findByText('ASM-100');
    expect(screen.queryByRole('button', { name: /^Delete MFG/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select part MFG-200' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select part MFG-300' }));
    expect(screen.getByText(/parts? selected$/).parentElement).toHaveTextContent('2 parts selected');
    fireEvent.click(screen.getByRole('button', { name: /delete selected/i }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Delete 2 selected parts?');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(mockedApi.deletePart).toHaveBeenCalledTimes(2));
    expect(mockedApi.deletePart).toHaveBeenCalledWith(2);
    expect(mockedApi.deletePart).toHaveBeenCalledWith(3);
    await waitFor(() => expect(screen.queryByText('MFG-200')).not.toBeInTheDocument());
    expect(screen.queryByText('MFG-300')).not.toBeInTheDocument();
  });

  it('select-all covers the visible rows and the bulk bar hides Delete without parts:delete', async () => {
    mockRole = 'manager';
    renderParts();
    await screen.findByText('ASM-100');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select all visible parts' }));
    expect(screen.getByText(/parts? selected$/).parentElement).toHaveTextContent('4 parts selected');
    expect(screen.getByRole('button', { name: /copy list/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /delete selected/i })).not.toBeInTheDocument();
  });
});

describe('header overflow menu', () => {
  const openMenu = async () => {
    renderParts();
    await screen.findByText('ASM-100');
    fireEvent.click(screen.getByRole('button', { name: 'More parts actions' }));
    return screen.getByRole('menu');
  };

  it('gives an admin Import parts, Import BOM and Export CSV', async () => {
    const menu = await openMenu();
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map(item => item.textContent)
    ).toEqual(['Import parts…', 'Import BOM…', 'Export CSV']);
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Import parts…' }));
    expect(await screen.findByText('import center page')).toBeInTheDocument();
  });

  it('gives a supervisor Import BOM (parts:create) but not the admin-only Import Center', async () => {
    mockRole = 'supervisor';
    const menu = await openMenu();
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map(item => item.textContent)
    ).toEqual(['Import BOM…', 'Export CSV']);
    expect(screen.getByRole('button', { name: /new part/i })).toBeInTheDocument();
  });

  it('gives a viewer Export CSV only, and no New part', async () => {
    mockRole = 'viewer';
    const menu = await openMenu();
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map(item => item.textContent)
    ).toEqual(['Export CSV']);
    expect(screen.queryByRole('button', { name: /new part/i })).not.toBeInTheDocument();
  });

  it('Export CSV downloads the filtered list', async () => {
    const createObjectURL = jest.fn(() => 'blob:parts');
    const revokeObjectURL = jest.fn();
    Object.assign(URL, { createObjectURL, revokeObjectURL });
    const click = jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    const menu = await openMenu();
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Export CSV' }));
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(await screen.findByText('Exported 4 parts')).toBeInTheDocument();
    click.mockRestore();
  });
});

describe('legacy device filters', () => {
  it('apply through the migration: single type, status and showBOMComponents become the new filters', async () => {
    window.localStorage.setItem(
      'werco.parts.savedFilters.v1',
      JSON.stringify([
        {
          id: 'old',
          name: 'Old pending',
          search: '',
          typeFilter: 'manufactured',
          statusFilter: 'pending_approval',
          showBOMComponents: true,
          viewMode: 'grid',
          createdAt: '2026-01-01',
        },
      ])
    );
    renderParts();
    await screen.findByText('ASM-100');
    fireEvent.click(within(rail()).getByRole('button', { name: 'Old pending' }));
    expect(within(rail()).getByRole('checkbox', { name: /^Manufactured/ })).toBeChecked();
    expect(within(rail()).getByRole('checkbox', { name: /^Pending/ })).toBeChecked();
    expect(within(rail()).getByRole('radio', { name: 'Every part' })).toBeChecked();
    expect(resultCount()).toHaveTextContent('1 part');
    expect(screen.getByText('MFG-400')).toBeInTheDocument();
  });
});
