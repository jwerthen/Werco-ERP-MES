/**
 * Parts & Assemblies — customer-first landing.
 *
 * `/parts` opens on one card per customer; a card opens `/parts?customer=<name>` (one
 * customer's parts, no Customer column, no Group by, facet counts of that customer alone);
 * `?customer=` (empty) is "No customer"; `?view=all` is the full list, unchanged.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import api from '../services/api';
import { Part } from '../types';
import PartsNew from './PartsNew';
import { ToastProvider } from '../components/ui';

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: 'admin', is_superuser: false, is_active: true },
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
  part({ id: 1, part_number: 'ASM-100', part_type: 'assembly', customer_name: 'Customer B' }),
  part({ id: 2, part_number: 'MFG-200', customer_name: 'Customer A', standard_cost: 0 }),
  // Same customer, another spelling: merged by the trim + case-insensitive rule.
  part({ id: 3, part_number: 'MFG-300', customer_name: ' customer a ', status: 'obsolete' }),
  part({ id: 4, part_number: 'MFG-400', status: 'pending_approval', customer_part_number: 'CPN-77' }),
  // A BOM component of ASM-100 with no customer of its own.
  part({ id: 5, part_number: 'CMP-500' }),
  part({ id: 6, part_number: 'MFG-600', customer_name: 'Customer C' }),
];

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="location">{`${location.pathname}${location.search}`}</output>;
}

const renderParts = (entry = '/parts') =>
  render(
    <ToastProvider>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route
            path="/parts"
            element={
              <>
                <PartsNew />
                <LocationProbe />
              </>
            }
          />
          <Route path="/parts/:id" element={<div>part detail page</div>} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );

const location = () => screen.getByTestId('location').textContent;
const cards = () => screen.getAllByRole('listitem').map(item => item.textContent || '');
const cardLink = (name: RegExp) => screen.getByRole('link', { name });
const rail = () => screen.getByRole('complementary', { name: 'Part filters' });

beforeEach(() => {
  jest.clearAllMocks();
  window.localStorage.clear();
  sessionStorage.clear();
  mockedApi.listWorkspaceRecords.mockResolvedValue([]);
  mockedApi.listTeamWorkspaceRecords.mockResolvedValue({ items: [], can_manage: true });
  mockedApi.getParts.mockResolvedValue(PARTS);
  mockedApi.getBOMs.mockResolvedValue([
    { part_id: 1, items: [{ id: 11, component_part_id: 5, quantity: 4, item_number: 1 }] },
  ] as any);
  mockedApi.getCustomerNames.mockResolvedValue([{ id: 9, name: 'Customer A' }] as any);
});

describe('customers landing', () => {
  it('opens on customer cards with counts, type chips and attention, No customer last', async () => {
    renderParts();
    await screen.findByRole('link', { name: /^Customer A, 2 parts$/ });
    expect(screen.getByRole('heading', { level: 1, name: 'Parts & Assemblies' })).toBeInTheDocument();
    const views = screen.getByRole('group', { name: 'Parts view' });
    expect(within(views).getByRole('button', { name: 'By customer' })).toHaveAttribute('aria-pressed', 'true');
    expect(within(views).getByRole('button', { name: 'All parts' })).toHaveAttribute('aria-pressed', 'false');
    // Top-level only: CMP-500 sits under ASM-100, so the No customer card counts 1, not 2.
    expect(screen.getByText('3 customers · 5 parts')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.queryByRole('complementary', { name: 'Part filters' })).not.toBeInTheDocument();
    // Most parts first (ties A-Z), No customer last.
    expect(cards()).toEqual([
      'Customer A2parts2 Manufactured1 not costed · 1 obsolete',
      'Customer B1part1 AssemblyAll costed · all active',
      'Customer C1part1 ManufacturedAll costed · all active',
      'No customer1part1 ManufacturedAll costed · 1 pending',
    ]);
    expect(mockedApi.getParts).toHaveBeenCalledTimes(1);
    expect(mockedApi.getParts).toHaveBeenCalledWith({ include_bom_components: true });
  });

  it('sorts by name and switches to a remembered List layout', async () => {
    const view = renderParts();
    await screen.findByRole('link', { name: /^Customer A/ });
    fireEvent.change(screen.getByLabelText('Sort'), { target: { value: 'name' } });
    expect(cards().map(text => text.slice(0, 11))).toEqual([
      'Customer A2',
      'Customer B1',
      'Customer C1',
      'No customer',
    ]);

    fireEvent.click(screen.getByRole('button', { name: 'List' }));
    expect(screen.getByRole('button', { name: 'List' })).toHaveAttribute('aria-pressed', 'true');
    const table = screen.getByRole('table');
    expect(
      within(table)
        .getAllByRole('columnheader')
        .map(cell => cell.textContent)
    ).toEqual(['Customer', 'Parts', 'Assemblies', 'Not costed', 'Pending / obsolete', 'Open']);
    expect(within(table).getByRole('link', { name: 'Customer B' }).closest('tr')).toHaveTextContent(
      'Customer B1100 / 0'
    );
    expect(window.localStorage.getItem('werco.parts.customerLayout.v1')).toBe('list');

    view.unmount();
    renderParts();
    await screen.findByRole('table');
    expect(screen.getByRole('button', { name: 'List' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('search filters cards by name and offers the matching parts in All parts', async () => {
    renderParts();
    await screen.findByRole('link', { name: /^Customer A/ });
    const search = screen.getByRole('searchbox', { name: 'Search customers and parts' });

    fireEvent.change(search, { target: { value: 'customer b' } });
    expect(cards()).toHaveLength(1);
    expect(cardLink(/^Customer B/)).toBeInTheDocument();

    fireEvent.change(search, { target: { value: 'cpn-77' } });
    expect(screen.getByTestId('empty-state')).toHaveTextContent('No customers match "cpn-77"');
    expect(await screen.findByText(/1 part matches/)).toHaveTextContent('1 part matches “cpn-77” — show them');
    fireEvent.click(screen.getByRole('button', { name: 'show them' }));
    expect(location()).toBe('/parts?view=all');
    expect(screen.getByRole('searchbox', { name: 'Search parts' })).toHaveValue('cpn-77');
    await waitFor(() =>
      expect(screen.getByText(/^\d+ parts?$/, { selector: '[aria-live="polite"]' })).toHaveTextContent('1 part')
    );
    expect(screen.getByText('MFG-400')).toBeInTheDocument();
  });

  it('shows an empty state when nothing matches', async () => {
    renderParts();
    await screen.findByRole('link', { name: /^Customer A/ });
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search customers and parts' }), {
      target: { value: 'nothing-here' },
    });
    expect(screen.getByTestId('empty-state')).toHaveTextContent('No customers match "nothing-here"');
    await new Promise(resolve => setTimeout(resolve, 300));
    expect(screen.queryByText(/show them/)).not.toBeInTheDocument();
  });
});

describe('one customer', () => {
  it("a card opens that customer's parts without the Customer column or Group by", async () => {
    renderParts();
    fireEvent.click(await screen.findByRole('link', { name: /^Customer A/ }));
    expect(location()).toBe('/parts?customer=Customer+A');
    expect(screen.getByRole('heading', { level: 1, name: 'Customer A' })).toBeInTheDocument();
    expect(screen.getByText('2 parts · 0 assemblies · 1 not costed')).toBeInTheDocument();
    expect(screen.getByRole('searchbox', { name: 'Search Customer A parts' })).toHaveAttribute(
      'placeholder',
      'Search Customer A parts'
    );
    expect(screen.getByText('MFG-200')).toBeInTheDocument();
    expect(screen.getByText('MFG-300')).toBeInTheDocument();
    expect(screen.queryByText('ASM-100')).not.toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'Customer' })).not.toBeInTheDocument();
    expect(screen.queryByText('Group by')).not.toBeInTheDocument();
    // Facet counts are this customer's alone.
    const r = within(rail());
    expect(r.getByRole('checkbox', { name: 'Manufactured 2' })).toBeInTheDocument();
    expect(r.getByRole('checkbox', { name: 'Assembly 0' })).toBeInTheDocument();
    expect(r.getByRole('checkbox', { name: 'Obsolete 1' })).toBeInTheDocument();
    expect(r.getByRole('checkbox', { name: 'Not costed 1' })).toBeInTheDocument();

    // Filters still work, and select-all reaches only the rows on screen.
    fireEvent.click(r.getByRole('checkbox', { name: /^Obsolete/ }));
    expect(screen.queryByText('MFG-200')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select all visible parts' }));
    expect(screen.getByText(/parts? selected$/).parentElement).toHaveTextContent('1 part selected');
  });

  it('scopes the search to the customer', async () => {
    renderParts('/parts?customer=Customer%20A');
    await screen.findByText('MFG-200');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search Customer A parts' }), {
      target: { value: 'mfg' },
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Remove filter Search: mfg' })).toBeInTheDocument());
    expect(screen.getByText('MFG-200')).toBeInTheDocument();
    expect(screen.queryByText('MFG-600')).not.toBeInTheDocument();
  });

  it('the No customer card opens the blank-customer parts (?customer=)', async () => {
    renderParts();
    fireEvent.click(await screen.findByRole('link', { name: /^No customer/ }));
    expect(location()).toBe('/parts?customer=');
    expect(screen.getByRole('heading', { level: 1, name: 'No customer' })).toBeInTheDocument();
    expect(screen.getByText('MFG-400')).toBeInTheDocument();
    // CMP-500 sits on a BOM, so Top level only shows it under its assembly, not here.
    expect(screen.queryByText('CMP-500')).not.toBeInTheDocument();
    fireEvent.click(within(rail()).getByRole('radio', { name: 'Every part' }));
    expect(screen.getByText('CMP-500')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'New part' })).toBeInTheDocument();
  });

  it("expands a customer's assembly to components that carry no customer", async () => {
    renderParts('/parts?customer=customer%20b');
    fireEvent.click(await screen.findByRole('button', { name: 'Expand BOM for ASM-100' }));
    expect(screen.getByText('CMP-500').closest('tr')).toHaveTextContent('× 4');
  });

  it('switches customer with the Switch customer control', async () => {
    renderParts('/parts?customer=Customer%20A');
    await screen.findByText('MFG-200');
    const combo = screen.getByRole('combobox', { name: 'Switch customer' });
    fireEvent.click(combo);
    fireEvent.click(await screen.findByRole('option', { name: /Customer C/ }));
    expect(location()).toBe('/parts?customer=Customer+C');
    expect(screen.getByRole('heading', { level: 1, name: 'Customer C' })).toBeInTheDocument();
    expect(screen.getByText('MFG-600')).toBeInTheDocument();
    expect(screen.queryByText('MFG-200')).not.toBeInTheDocument();
  });

  it('All customers goes back to the landing', async () => {
    renderParts('/parts?customer=Customer%20C');
    fireEvent.click(await screen.findByRole('link', { name: 'All customers' }));
    expect(location()).toBe('/parts');
    expect(await screen.findByRole('link', { name: /^Customer A/ })).toBeInTheDocument();
  });

  it('New <customer> part opens the modal with the customer linked', async () => {
    renderParts('/parts?customer=customer%20a');
    fireEvent.click(await screen.findByRole('button', { name: 'New Customer A part' }));
    const dialog = await screen.findByRole('dialog');
    await waitFor(() =>
      expect(within(dialog).getByRole('combobox', { name: /^customer$/i })).toHaveValue('Customer A')
    );
    expect(within(dialog).getByText('Linked to customer record')).toBeInTheDocument();
  });

  it('New part for a customer with no record prefills the name as free text', async () => {
    renderParts('/parts?customer=Customer%20C');
    fireEvent.click(await screen.findByRole('button', { name: 'New Customer C part' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('combobox', { name: /^customer$/i })).toHaveValue('Customer C');
    expect(within(dialog).getByText('Free text, not linked: pick from the list to link')).toBeInTheDocument();
  });
});

describe('All parts view', () => {
  it('keeps the full list with the Customer column and Group by', async () => {
    renderParts();
    await screen.findByRole('link', { name: /^Customer A/ });
    fireEvent.click(screen.getByRole('button', { name: 'All parts' }));
    expect(location()).toBe('/parts?view=all');
    expect(screen.getByRole('columnheader', { name: 'Customer' })).toBeInTheDocument();
    expect(within(rail()).getByRole('radio', { name: 'Customer' })).toBeInTheDocument();
    expect(screen.getByText('ASM-100')).toBeInTheDocument();
    expect(screen.getByText('MFG-600')).toBeInTheDocument();
  });

  it('applying a device-saved view from a customer screen moves to All parts', async () => {
    window.localStorage.setItem(
      'werco.parts.savedFilters.v1',
      JSON.stringify([{ id: 'v1', name: 'Assemblies', createdAt: '2026-01-01', types: 'assembly' }])
    );
    renderParts('/parts?customer=Customer%20A');
    await screen.findByText('MFG-200');
    fireEvent.click(within(rail()).getByRole('button', { name: 'Assemblies' }));
    expect(location()).toBe('/parts?view=all');
    expect(screen.getByText('ASM-100')).toBeInTheDocument();
    expect(screen.queryByText('MFG-200')).not.toBeInTheDocument();
  });
});
