import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import GlobalSearch from './GlobalSearch';
import api from '../services/api';
import { EntitySearchResponse, EntitySearchResult } from '../types/search';

const navigate = jest.fn();
let denied = new Set<string>();
jest.mock('react-router-dom', () => ({ ...jest.requireActual('react-router-dom'), useNavigate: () => navigate }));
jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ can: (permission: string) => !denied.has(permission) }),
}));
jest.mock('../services/api', () => ({
  __esModule: true,
  default: { getRecentItems: jest.fn(), search: jest.fn(), naturalLanguageSearch: jest.fn() },
}));

const search = api.search as jest.MockedFunction<typeof api.search>;
// Shapes mirror backend/app/services/search_service.py: a bom_line row carries the CHILD part id,
// the child part number as title, "Find #<n> in <parent PN> Rev <parent rev>" and the `list` icon;
// a document row is "<title> · Rev <rev> · <status>" with the `document` icon.
const bomLine: EntitySearchResult = {
  id: 42,
  type: 'bom_line',
  title: 'ACME-110',
  subtitle: 'Find #3 in ACME-100 Rev B',
  url: '/parts/42',
  icon: 'list',
};
const doc: EntitySearchResult = {
  id: 7,
  type: 'document',
  title: 'DWG-ACME-100',
  subtitle: 'Weld spec · Rev C · obsolete',
  url: '/documents?document=7',
  icon: 'document',
};
const response = (results: EntitySearchResult[]): EntitySearchResponse => ({
  query: 'ACME',
  total: results.length,
  results,
  categories: Object.fromEntries(results.map(r => [r.type, 1])),
  offset: 0,
  limit: 25,
  has_more: false,
});

beforeEach(() => {
  jest.useFakeTimers();
  jest.clearAllMocks();
  denied = new Set(['admin:settings']);
  (api.getRecentItems as jest.Mock).mockResolvedValue([]);
  search.mockResolvedValue(response([]));
});
afterEach(() => jest.useRealTimers());

async function typeQuery(value: string) {
  await act(async () => {
    render(
      <MemoryRouter>
        <GlobalSearch isOpen onClose={jest.fn()} />
      </MemoryRouter>
    );
    jest.advanceTimersByTime(100);
  });
  fireEvent.change(screen.getByLabelText('Search across your workspace'), { target: { value } });
  await act(async () => {
    jest.advanceTimersByTime(200);
  });
}

const sentTypes = () => (search.mock.calls[search.mock.calls.length - 1]?.[1] ?? '').split(',');

it('sends bom_line and document when the user can open parts and documents', async () => {
  await typeQuery('ACME');
  expect(sentTypes()).toEqual(expect.arrayContaining(['bom_line', 'document']));
});

it('omits document when the user cannot open /documents', async () => {
  denied.add('work_orders:view');
  await typeQuery('ACME');
  expect(sentTypes()).toContain('bom_line');
  expect(sentTypes()).not.toContain('document');
});

it('omits bom_line when the user cannot open /parts', async () => {
  denied.add('parts:view');
  await typeQuery('ACME');
  expect(sentTypes()).toContain('document');
  expect(sentTypes()).not.toContain('bom_line');
});

it('renders the BOM line and document labels and navigates a document hit to its deep link', async () => {
  search.mockResolvedValue(response([bomLine, doc]));
  await typeQuery('ACME');
  expect(screen.getByText('BOM Line')).toBeInTheDocument();
  expect(screen.getByText('Document')).toBeInTheDocument();
  expect(screen.getByText('Weld spec · Rev C · obsolete')).toBeInTheDocument();
  expect(screen.getByText('Find #3 in ACME-100 Rev B')).toBeInTheDocument();
  fireEvent.click(screen.getByText('DWG-ACME-100'));
  expect(navigate).toHaveBeenCalledWith('/documents?document=7');
});

it('opens the child part for a BOM line hit', async () => {
  search.mockResolvedValue(response([bomLine]));
  await typeQuery('ACME');
  fireEvent.click(screen.getByText('ACME-110'));
  expect(navigate).toHaveBeenCalledWith('/parts/42');
});

it('mentions drawings, BOM item numbers and documents in the empty state', async () => {
  await typeQuery('nothing');
  expect(screen.getByText(/drawings, BOM item #s, documents/)).toBeInTheDocument();
});

it('lists a child used on two BOM lines twice without a duplicate-key warning', async () => {
  const consoleError = jest.spyOn(console, 'error').mockImplementation(() => {});
  const second: EntitySearchResult = { ...bomLine, subtitle: 'Find #7 in ACME-200 Rev A' };
  search.mockResolvedValue({ ...response([bomLine, second]), categories: { bom_line: 2 } });
  await typeQuery('ACME');
  expect(screen.getByText('Find #3 in ACME-100 Rev B')).toBeInTheDocument();
  expect(screen.getByText('Find #7 in ACME-200 Rev A')).toBeInTheDocument();
  expect(document.getElementById('workspace-search-option-1')).not.toBeNull();
  const keyWarnings = consoleError.mock.calls.filter(args => String(args[0]).includes('same key'));
  expect(keyWarnings).toEqual([]);
  consoleError.mockRestore();
});
