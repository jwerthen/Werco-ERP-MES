import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import SearchResults from './SearchResults';
import { EntitySearchResponse } from '../types/search';

let denied = new Set<string>();
jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ can: (permission: string) => !denied.has(permission) }),
}));
jest.mock('../context/CompanyContext', () => ({ useCompany: () => ({ currentCompany: { id: 1 } }) }));
jest.mock('../services/api', () => ({ __esModule: true, default: { search: jest.fn() } }));
const search = api.search as jest.MockedFunction<typeof api.search>;
const fixture = (title: string, extra: Partial<EntitySearchResponse> = {}): EntitySearchResponse => ({
  query: 'OLD',
  total: 30,
  offset: 0,
  limit: 25,
  has_more: true,
  categories: { part: 30 },
  results: [{ id: 1, type: 'part', title, subtitle: 'Plate', matched_alias: 'OLD', url: '/parts/1', icon: 'cube' }],
  ...extra,
});
beforeEach(() => {
  jest.clearAllMocks();
  denied = new Set();
});
const renderPage = () =>
  render(
    <MemoryRouter initialEntries={['/search?q=OLD']}>
      <SearchResults />
    </MemoryRouter>
  );
it('shows the full total, retired number, and requests subsequent pages and types', async () => {
  search.mockResolvedValue(fixture('CURRENT'));
  renderPage();
  await screen.findByText('Formerly OLD');
  expect(screen.getByText('1–1 of 30 matches')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Next' }));
  await waitFor(() =>
    expect(search).toHaveBeenLastCalledWith(
      'OLD',
      'part,work_order,customer,bom,routing,user,vendor,purchase_order,quote,bom_line,document',
      { offset: 25, limit: 25 }
    )
  );
  fireEvent.change(screen.getByLabelText('Record type'), { target: { value: 'part' } });
  await waitFor(() => expect(search).toHaveBeenLastCalledWith('OLD', 'part', { offset: 0, limit: 25 }));
});
it('drops an older query response after the user submits another query', async () => {
  let finish!: (data: EntitySearchResponse) => void;
  search
    .mockImplementationOnce(
      () =>
        new Promise(resolve => {
          finish = resolve;
        })
    )
    .mockResolvedValue(fixture('NEW HIT'));
  renderPage();
  fireEvent.change(screen.getByLabelText('Search records'), { target: { value: 'NEW' } });
  fireEvent.click(screen.getByRole('button', { name: 'Search' }));
  await screen.findByText('NEW HIT');
  await act(async () => finish(fixture('OLD HIT')));
  expect(screen.queryByText('OLD HIT')).not.toBeInTheDocument();
  expect(screen.getByText('NEW HIT')).toBeInTheDocument();
});

it('offers a safe reset when a bookmarked page is beyond the last result', async () => {
  search.mockResolvedValue(fixture('unused', { results: [], total: 30, has_more: false }));
  render(
    <MemoryRouter initialEntries={['/search?q=OLD&offset=100']}>
      <SearchResults />
    </MemoryRouter>
  );
  await screen.findByText('No results on this page. 30 matches are available.');
  fireEvent.click(screen.getByRole('button', { name: 'First page' }));
  await waitFor(() => expect(search).toHaveBeenLastCalledWith('OLD', expect.any(String), { offset: 0, limit: 25 }));
});

it('labels BOM line and document hits and links a document to its deep link', async () => {
  search.mockResolvedValue(
    fixture('unused', {
      total: 2,
      has_more: false,
      categories: { bom_line: 1, document: 1 },
      results: [
        {
          id: 42,
          type: 'bom_line',
          title: 'ACME-110',
          subtitle: 'Find #3 in ACME-100 Rev B',
          url: '/parts/42',
          icon: 'list',
        },
        {
          id: 7,
          type: 'document',
          title: 'DWG-ACME-100',
          subtitle: 'Weld spec · Rev C · released',
          url: '/documents?document=7',
          icon: 'document',
        },
      ],
    })
  );
  renderPage();
  await screen.findByText('DWG-ACME-100');
  expect(screen.getByText('BOM lines', { selector: 'span' })).toBeInTheDocument();
  expect(screen.getByText('Documents', { selector: 'span' })).toBeInTheDocument();
  expect(screen.getByText('DWG-ACME-100').closest('a')).toHaveAttribute('href', '/documents?document=7');
  expect(screen.getByText('ACME-110').closest('a')).toHaveAttribute('href', '/parts/42');
});

it('does not request documents when the user cannot open /documents', async () => {
  denied.add('work_orders:view');
  search.mockResolvedValue(fixture('CURRENT'));
  renderPage();
  await screen.findByText('CURRENT');
  const types = (search.mock.calls[search.mock.calls.length - 1][1] ?? '').split(',');
  expect(types).toContain('bom_line');
  expect(types).not.toContain('document');
  expect(screen.queryByRole('option', { name: 'Documents' })).not.toBeInTheDocument();
});

it('renders every BOM line of a child used on two lines without a duplicate-key warning', async () => {
  const consoleError = jest.spyOn(console, 'error').mockImplementation(() => {});
  const line = (subtitle: string) => ({
    id: 42,
    type: 'bom_line',
    title: 'ACME-110',
    subtitle,
    url: '/parts/42',
    icon: 'list',
  });
  search.mockResolvedValue(
    fixture('unused', {
      total: 2,
      has_more: false,
      categories: { bom_line: 2 },
      results: [line('Find #3 in ACME-100 Rev B'), line('Find #7 in ACME-200 Rev A')],
    })
  );
  renderPage();
  await screen.findByText('Find #7 in ACME-200 Rev A');
  expect(screen.getByText('Find #3 in ACME-100 Rev B')).toBeInTheDocument();
  expect(screen.getAllByText('ACME-110')).toHaveLength(2);
  const keyWarnings = consoleError.mock.calls.filter(args => String(args[0]).includes('same key'));
  expect(keyWarnings).toEqual([]);
  consoleError.mockRestore();
});
