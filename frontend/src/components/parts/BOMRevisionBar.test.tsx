/**
 * BOMRevisionBar (Unit Change Log PR 7c) — the BOM tab's revision picker: lists every live BOM of
 * the part with its status and Active marker, routes a pick back to the page (null = the active
 * BOM), opens the compare page with sensible defaults, and exports the revision on screen for the
 * export roles only. Fictitious data only.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import { BOMRevisionBar, bomRevisionLabel, defaultCompareFrom } from './BOMRevisionBar';
import { saveImportDownload } from '../imports/RecoverableImport';
import type { BOM } from '../../types/engineering';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getBOMsForPart: jest.fn(),
    exportBOM: jest.fn(),
  },
}));

jest.mock('../imports/RecoverableImport', () => ({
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

const rev0 = makeBom({ id: 11, revision: '0', status: 'released', is_active: false });
const rev1 = makeBom({ id: 12, revision: '1', status: 'released', is_active: true });
const rev2Draft = makeBom({ id: 13, revision: '2', status: 'draft', is_active: false });

function LocationProbe() {
  const loc = useLocation();
  return <output data-testid="location">{loc.pathname + loc.search}</output>;
}

const renderBar = (props: Partial<React.ComponentProps<typeof BOMRevisionBar>> = {}) => {
  const onSelectBom = jest.fn();
  render(
    <MemoryRouter initialEntries={['/parts/100?tab=bom']}>
      <ToastProvider>
        <Routes>
          <Route
            path="*"
            element={
              <>
                <BOMRevisionBar partId={100} currentBom={rev1} onSelectBom={onSelectBom} canExport {...props} />
                <LocationProbe />
              </>
            }
          />
        </Routes>
      </ToastProvider>
    </MemoryRouter>
  );
  return { onSelectBom };
};

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getBOMsForPart.mockResolvedValue([rev1, rev0]);
});

describe('pure helpers', () => {
  it('labels a BOM with revision, status and the Active marker', () => {
    expect(bomRevisionLabel(rev1)).toBe('Rev 1 · released · Active');
    expect(bomRevisionLabel(rev0)).toBe('Rev 0 · released');
    expect(bomRevisionLabel({ ...rev0, revision: '' })).toBe('Rev (no revision) · released');
  });

  it('defaults the compare FROM side to the active BOM, else the newest older one', () => {
    expect(defaultCompareFrom([rev0, rev1, rev2Draft], rev2Draft)?.id).toBe(rev1.id);
    expect(defaultCompareFrom([rev0, rev1], rev1)?.id).toBe(rev0.id);
    expect(defaultCompareFrom([rev1], rev1)).toBeNull();
  });
});

describe('BOMRevisionBar', () => {
  it('lists every BOM of the part, sorted, with the active one selected', async () => {
    renderBar();
    await waitFor(() => expect(mockApi.getBOMsForPart).toHaveBeenCalledWith(100));
    const picker = (await screen.findByLabelText('BOM revision')) as HTMLSelectElement;
    await waitFor(() => expect(picker.options).toHaveLength(2));
    expect(Array.from(picker.options).map(o => o.textContent)).toEqual([
      'Rev 0 · released',
      'Rev 1 · released · Active',
    ]);
    expect(picker.value).toBe(String(rev1.id));
    expect(screen.getByText('Active')).toBeInTheDocument();
  });

  it('selecting an inactive revision passes its id; selecting the active one passes null', async () => {
    const { onSelectBom } = renderBar();
    const picker = (await screen.findByLabelText('BOM revision')) as HTMLSelectElement;
    await waitFor(() => expect(picker.options).toHaveLength(2));
    fireEvent.change(picker, { target: { value: String(rev0.id) } });
    expect(onSelectBom).toHaveBeenLastCalledWith(rev0.id);
    fireEvent.change(picker, { target: { value: String(rev1.id) } });
    expect(onSelectBom).toHaveBeenLastCalledWith(null);
  });

  it('warns when the revision on screen is not the active BOM and offers the way back', async () => {
    const { onSelectBom } = renderBar({ currentBom: rev0 });
    expect(await screen.findByText(/which is not the active BOM/)).toBeInTheDocument();
    expect(await screen.findByText(/New work orders use the active Rev 1/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show active BOM' }));
    expect(onSelectBom).toHaveBeenCalledWith(null);
  });

  it('opens the compare page from the active BOM to the revision on screen', async () => {
    renderBar({ currentBom: rev0 });
    fireEvent.click(await screen.findByRole('button', { name: /Compare revisions/ }));
    expect(screen.getByTestId('location').textContent).toBe(`/parts/100/bom-compare?from=${rev1.id}&to=${rev0.id}`);
  });

  it('hides Compare when the part has only one BOM', async () => {
    mockApi.getBOMsForPart.mockResolvedValue([rev1]);
    renderBar();
    await waitFor(() => expect(mockApi.getBOMsForPart).toHaveBeenCalled());
    await screen.findByLabelText('BOM revision');
    expect(screen.queryByRole('button', { name: /Compare revisions/ })).not.toBeInTheDocument();
  });

  it('exports the revision on screen and saves the file', async () => {
    const blob = new Blob(['x']);
    mockApi.exportBOM.mockResolvedValue({ blob, filename: 'ZZ-100-TEST-A_rev_0_bom.xlsx' });
    renderBar({ currentBom: rev0 });
    fireEvent.click(await screen.findByRole('button', { name: /Export Rev 0/ }));
    await waitFor(() => expect(mockApi.exportBOM).toHaveBeenCalledWith(rev0.id, 'xlsx'));
    await waitFor(() => expect(saveImportDownload).toHaveBeenCalledWith(blob, 'ZZ-100-TEST-A_rev_0_bom.xlsx'));
  });

  it('shows the server refusal verbatim when the export is refused', async () => {
    mockApi.exportBOM.mockRejectedValue({ response: { data: { detail: 'Not enough permissions' } } });
    renderBar();
    fireEvent.click(await screen.findByRole('button', { name: /Export Rev 1/ }));
    expect(await screen.findByText('Not enough permissions')).toBeInTheDocument();
    expect(saveImportDownload).not.toHaveBeenCalled();
  });

  it('offers no export without the export roles', async () => {
    renderBar({ canExport: false });
    await screen.findByLabelText('BOM revision');
    expect(screen.queryByRole('button', { name: /Export Rev/ })).not.toBeInTheDocument();
  });

  it('still shows the BOM on screen when the list read fails', async () => {
    mockApi.getBOMsForPart.mockRejectedValue(new Error('down'));
    renderBar();
    const picker = (await screen.findByLabelText('BOM revision')) as HTMLSelectElement;
    await waitFor(() => expect(mockApi.getBOMsForPart).toHaveBeenCalled());
    expect(Array.from(picker.options).map(o => o.textContent)).toEqual(['Rev 1 · released · Active']);
  });
});
