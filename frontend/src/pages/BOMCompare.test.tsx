/**
 * BOMCompare page (Unit Change Log PR 7c) — `/parts/:id/bom-compare?from=&to=`.
 *
 * It renders the server's pairing verbatim (added / removed / changed rows, changed fields lit,
 * unpaired blank-or-duplicate find # lines listed apart and never paired), keeps the two sides and
 * the "show unchanged" toggle in the URL, and exports each side for the export roles only.
 * Fictitious data only: ZZ-100-TEST-A rev 0/1, components ZZ-200-TEST-B and ZZ-201-TEST-C.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui';
import BOMCompare, { componentLabel } from './BOMCompare';
import { saveImportDownload } from '../components/imports/RecoverableImport';
import type { BOM } from '../types/engineering';
import type { BOMCompareLine, BOMCompareResult } from '../types/bomCompare';

let mockRole = 'manager';
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1, role: mockRole, is_superuser: false } }),
}));

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getPart: jest.fn(),
    getBOMsForPart: jest.fn(),
    compareBOMs: jest.fn(),
    exportBOM: jest.fn(),
  },
}));

jest.mock('../components/imports/RecoverableImport', () => ({
  __esModule: true,
  saveImportDownload: jest.fn(),
}));

const mockApi = api as jest.Mocked<typeof api>;

const makeBom = (overrides: Partial<BOM>): BOM => ({
  id: 1,
  part_id: 100,
  revision: '0',
  bom_type: 'standard',
  status: 'released',
  is_active: false,
  items: [],
  ...overrides,
});
const rev0 = makeBom({ id: 21, revision: '0', is_active: false });
const rev1 = makeBom({ id: 22, revision: '1', is_active: true });

const line = (overrides: Partial<BOMCompareLine> & Pick<BOMCompareLine, 'bom_item_id'>): BOMCompareLine => ({
  item_number: null,
  find_number: null,
  component_part_id: 200,
  component_part_number: 'ZZ-200-TEST-B',
  component_revision: 'A',
  component_name: 'Bracket',
  quantity: 1,
  unit_of_measure: 'each',
  item_type: 'make',
  line_type: 'component',
  sourcing: 'in_house',
  splice_group: null,
  reference_designator: null,
  is_optional: false,
  ...overrides,
});
const partC = {
  component_part_id: 201,
  component_part_number: 'ZZ-201-TEST-C',
  component_revision: 'B',
  component_name: 'Plate',
};

const compareResult: BOMCompareResult = {
  part_id: 100,
  part_number: 'ZZ-100-TEST-A',
  from_bom: { bom_id: rev0.id, revision: '0', status: 'released', is_active: false, line_count: 5 },
  to_bom: { bom_id: rev1.id, revision: '1', status: 'released', is_active: true, line_count: 4 },
  summary: { added: 1, removed: 1, changed: 1, unchanged: 1, unmatched_from: 2, unmatched_to: 1 },
  rows: [
    {
      key: '1',
      match_basis: 'find_number',
      status: 'changed',
      changed_fields: ['quantity'],
      from_line: line({ bom_item_id: 1, find_number: '1', item_number: 10, quantity: 2 }),
      to_line: line({ bom_item_id: 11, find_number: '1', item_number: 10, quantity: 4 }),
    },
    {
      key: '2',
      match_basis: 'find_number',
      status: 'removed',
      changed_fields: [],
      from_line: line({ bom_item_id: 2, find_number: '2', item_number: 20, ...partC }),
      to_line: null,
    },
    {
      key: '3',
      match_basis: 'find_number',
      status: 'added',
      changed_fields: [],
      from_line: null,
      to_line: line({ bom_item_id: 13, find_number: '3', item_number: 30, quantity: 6, ...partC }),
    },
    {
      key: '4',
      match_basis: 'find_number',
      status: 'unchanged',
      changed_fields: [],
      from_line: line({ bom_item_id: 4, find_number: '4', item_number: 40 }),
      to_line: line({ bom_item_id: 14, find_number: '4', item_number: 40 }),
    },
  ],
  unmatched: [
    {
      key: '7',
      reason: 'The key repeats and the component does not tell the lines apart.',
      from_lines: [
        line({ bom_item_id: 5, find_number: '7', item_number: 50 }),
        line({ bom_item_id: 6, find_number: '7', item_number: 60 }),
      ],
      to_lines: [line({ bom_item_id: 16, find_number: '7', item_number: 70, quantity: 2 })],
    },
  ],
};

function LocationProbe() {
  const loc = useLocation();
  return <output data-testid="location">{loc.search}</output>;
}

const renderPage = (search = `?from=${rev0.id}&to=${rev1.id}`) =>
  render(
    <MemoryRouter initialEntries={[`/parts/100/bom-compare${search}`]}>
      <ToastProvider>
        <Routes>
          <Route
            path="/parts/:id/bom-compare"
            element={
              <>
                <BOMCompare />
                <LocationProbe />
              </>
            }
          />
        </Routes>
      </ToastProvider>
    </MemoryRouter>
  );

const urlParam = (key: string) => new URLSearchParams(screen.getByTestId('location').textContent || '').get(key);

beforeEach(() => {
  jest.clearAllMocks();
  mockRole = 'manager';
  mockApi.getPart.mockResolvedValue({ id: 100, part_number: 'ZZ-100-TEST-A', name: 'Weldment', revision: '1' } as any);
  mockApi.getBOMsForPart.mockResolvedValue([rev1, rev0]);
  mockApi.compareBOMs.mockResolvedValue(compareResult);
});

it('labels a component by number and revision, falling back to its id', () => {
  expect(
    componentLabel({ component_part_id: 200, component_part_number: 'ZZ-200-TEST-B', component_revision: 'A' })
  ).toBe('ZZ-200-TEST-B rev A');
  expect(
    componentLabel({ component_part_id: 201, component_part_number: 'ZZ-201-TEST-C', component_revision: null })
  ).toBe('ZZ-201-TEST-C');
  expect(componentLabel({ component_part_id: 9, component_part_number: null, component_revision: null })).toBe(
    'Part #9'
  );
});

it('compares the two revisions named in the URL and renders the differing rows', async () => {
  renderPage();
  await waitFor(() => expect(mockApi.compareBOMs).toHaveBeenCalledWith(rev0.id, rev1.id));
  const table = await screen.findByRole('table', { name: 'BOM revision compare' });
  expect(within(table).getByText('From: Rev 0')).toBeInTheDocument();
  expect(within(table).getByText('To: Rev 1')).toBeInTheDocument();
  // Unchanged rows hidden by default; changed, removed and added shown.
  expect(within(table).getByText('changed')).toBeInTheDocument();
  expect(within(table).getByText('removed')).toBeInTheDocument();
  expect(within(table).getByText('added')).toBeInTheDocument();
  expect(within(table).queryByText('unchanged')).not.toBeInTheDocument();
  expect(within(table).getAllByText('Not on this revision')).toHaveLength(2);
  // Removed (nested component) and added (flat fields) both name ZZ-201-TEST-C rev B.
  expect(within(table).getAllByText('ZZ-201-TEST-C rev B', { selector: 'td' })).toHaveLength(2);
  const summary = screen.getByTestId('bom-compare-summary');
  expect(summary).toHaveTextContent('1 added');
  expect(summary).toHaveTextContent('1 removed');
  expect(summary).toHaveTextContent('1 changed');
  expect(summary).toHaveTextContent('1 unchanged');
  expect(summary).toHaveTextContent('3 not paired');
});

it('lights only the changed field on a changed row', async () => {
  renderPage();
  const table = await screen.findByRole('table', { name: 'BOM revision compare' });
  const changedRow = within(table).getByText('changed').closest('tr') as HTMLElement;
  const lit = changedRow.querySelectorAll('td[data-changed="true"]');
  expect(lit).toHaveLength(2); // the Qty cell on each side
  expect(Array.from(lit).map(td => td.textContent)).toEqual(['2 each', '4 each']);
});

it('lists lines the server could not pair apart, side by side, never paired', async () => {
  renderPage();
  const section = await screen.findByRole('region', { name: 'Lines not paired' });
  expect(within(section).getByText('Key 7')).toBeInTheDocument();
  expect(within(section).getByText(/component does not tell the lines apart/)).toBeInTheDocument();
  expect(within(section).getByText('Rev 0 (2)')).toBeInTheDocument();
  expect(within(section).getByText('Rev 1 (1)')).toBeInTheDocument();
  expect(within(section).getAllByText('Find 7')).toHaveLength(3);
  // None of them is drawn as an added / removed / changed row.
  const table = screen.getByRole('table', { name: 'BOM revision compare' });
  expect(within(table).queryByText('Item 50')).not.toBeInTheDocument();
});

it('keeps "show unchanged" in the URL and then shows unchanged rows', async () => {
  renderPage();
  const toggle = await screen.findByLabelText('Show unchanged lines');
  fireEvent.click(toggle);
  expect(urlParam('all')).toBe('1');
  const table = await screen.findByRole('table', { name: 'BOM revision compare' });
  expect(within(table).getByText('unchanged')).toBeInTheDocument();
});

it('defaults TO to the active BOM and FROM to the other revision when the URL names neither', async () => {
  renderPage('');
  await waitFor(() => expect(mockApi.compareBOMs).toHaveBeenCalledWith(rev0.id, rev1.id));
});

it('swapping the sides rewrites the URL and re-compares', async () => {
  renderPage();
  await screen.findByRole('table', { name: 'BOM revision compare' });
  fireEvent.click(screen.getByRole('button', { name: 'Swap from and to' }));
  expect(urlParam('from')).toBe(String(rev1.id));
  expect(urlParam('to')).toBe(String(rev0.id));
  await waitFor(() => expect(mockApi.compareBOMs).toHaveBeenLastCalledWith(rev1.id, rev0.id));
});

it('does not call the server when both sides are the same revision', async () => {
  renderPage(`?from=${rev1.id}&to=${rev1.id}`);
  expect(await screen.findByText('Pick two different revisions to compare.')).toBeInTheDocument();
  expect(mockApi.compareBOMs).not.toHaveBeenCalled();
});

it('says there is nothing to compare with fewer than two revisions', async () => {
  mockApi.getBOMsForPart.mockResolvedValue([rev1]);
  renderPage('');
  expect(await screen.findByText('Nothing to compare')).toBeInTheDocument();
  expect(mockApi.compareBOMs).not.toHaveBeenCalled();
});

it('shows the server refusal and retries on demand', async () => {
  mockApi.compareBOMs.mockRejectedValueOnce({ response: { data: { detail: 'BOM not found' } } });
  renderPage();
  expect(await screen.findByText('BOM not found')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /retry/i }));
  expect(await screen.findByRole('table', { name: 'BOM revision compare' })).toBeInTheDocument();
});

it('exports either side for the export roles', async () => {
  const blob = new Blob(['x']);
  mockApi.exportBOM.mockResolvedValue({ blob, filename: 'ZZ-100-TEST-A_rev_0_bom.xlsx' });
  renderPage();
  await screen.findByRole('table', { name: 'BOM revision compare' });
  expect(screen.getByRole('button', { name: /Export Rev 1/ })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /Export Rev 0/ }));
  await waitFor(() => expect(mockApi.exportBOM).toHaveBeenCalledWith(rev0.id, 'xlsx'));
  await waitFor(() => expect(saveImportDownload).toHaveBeenCalledWith(blob, 'ZZ-100-TEST-A_rev_0_bom.xlsx'));
});

it('offers no export outside the export roles', async () => {
  mockRole = 'quality';
  renderPage();
  await screen.findByRole('table', { name: 'BOM revision compare' });
  expect(screen.queryByRole('button', { name: /Export Rev/ })).not.toBeInTheDocument();
});
