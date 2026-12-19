/**
 * PartBOMTab — "Record change" on each BOM line (Unit Change Log PR 4c).
 *
 * Its own trailing column, outside the draft-only Edit / Delete cell, so it shows on a RELEASED
 * BOM; absent without `onRecordChange`; in the multi-level view only on this BOM's own lines.
 * Fictitious data only (unit TU-1000-A).
 */
import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PartBOMTab } from './PartBOMTab';
import { ToastProvider } from '../ui';
import { Part } from '../../types';
import { BOM, BOMExploded, BOMItem } from '../../types/engineering';
import api from '../../services/api';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    addBOMItem: jest.fn(),
    createBOM: jest.fn(),
    createMaterial: jest.fn(),
    createPart: jest.fn(),
    deleteBOM: jest.fn(),
    deleteBOMItem: jest.fn(),
    explodeBOM: jest.fn(),
    getDocuments: jest.fn(),
    getDocumentTypes: jest.fn(),
    uploadDocument: jest.fn(),
    getParts: jest.fn(),
    releaseBOM: jest.fn(),
    unreleaseBOM: jest.fn(),
    updateBOMItem: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const part: Part = {
  id: 1,
  version: 1,
  part_number: 'TU-1000-A',
  revision: '0',
  name: 'Test Unit',
  part_type: 'assembly',
  unit_of_measure: 'EA',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: false,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const line = (id: number, find: string, overrides: Partial<BOMItem> = {}): BOMItem => ({
  id,
  bom_id: 10,
  component_part_id: id + 100,
  item_number: id,
  find_number: find,
  quantity: 1,
  item_type: 'make',
  line_type: 'component',
  unit_of_measure: 'EA',
  scrap_factor: 0,
  is_optional: false,
  is_alternate: false,
  component_part: {
    id: id + 100,
    part_number: `TU-1000-A-${find}`,
    name: `Plate ${find}`,
    revision: '0',
    part_type: 'manufactured',
  },
  ...overrides,
});

const makeBom = (status: BOM['status'], items: BOMItem[] = [line(29, '29-2')]): BOM => ({
  id: 10,
  part_id: 1,
  revision: 'A',
  bom_type: 'manufacturing',
  status,
  is_active: true,
  items,
});

const renderTab = (bom: BOM, onRecordChange?: (item: BOMItem) => void) =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <PartBOMTab
          part={part}
          bom={bom}
          onBOMChanged={jest.fn().mockResolvedValue(undefined)}
          onRecordChange={onRecordChange}
        />
      </ToastProvider>
    </MemoryRouter>
  );

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getDocumentTypes.mockResolvedValue([]);
});

describe('PartBOMTab — Record change', () => {
  it('shows the action on a RELEASED BOM and hands the row to the caller', () => {
    const onRecordChange = jest.fn();
    renderTab(makeBom('released'), onRecordChange);
    fireEvent.click(screen.getByRole('button', { name: 'Record change for item 29-2' }));
    expect(onRecordChange).toHaveBeenCalledWith(expect.objectContaining({ id: 29, find_number: '29-2' }));
  });

  it('keeps the draft Edit / Delete cell beside it', () => {
    renderTab(makeBom('draft'), jest.fn());
    const row = screen.getByRole('button', { name: 'Record change for item 29-2' }).closest('tr') as HTMLElement;
    expect(within(row).getByRole('button', { name: 'Edit' })).toBeInTheDocument();
    expect(within(row).getByRole('button', { name: 'Delete TU-1000-A-29-2' })).toBeInTheDocument();
  });

  it('renders no column without onRecordChange', () => {
    renderTab(makeBom('released'));
    expect(screen.queryByRole('button', { name: /record change/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'Change log' })).not.toBeInTheDocument();
  });

  it('spans the empty-state row over the extra column', () => {
    renderTab(makeBom('released', []), jest.fn());
    const cell = screen.getByText(/No items yet/).closest('td') as HTMLTableCellElement;
    expect(cell.colSpan).toBe(11);
  });

  it('keeps the old span without the column', () => {
    renderTab(makeBom('released', []));
    const cell = screen.getByText(/No items yet/).closest('td') as HTMLTableCellElement;
    expect(cell.colSpan).toBe(10);
  });

  it("offers it in the multi-level view only on this BOM's own lines", async () => {
    const child = line(51, '51-1', { bom_id: 77, level: 1 });
    const parent = line(30, '30', {
      level: 0,
      children: [child],
      component_part: {
        id: 130,
        part_number: 'TU-1000-A-30',
        name: 'Sub',
        revision: '0',
        part_type: 'assembly',
        has_bom: true,
      },
    });
    const exploded: BOMExploded = {
      bom_id: 10,
      part_id: 1,
      part_number: 'TU-1000-A',
      part_name: 'Test Unit',
      revision: 'A',
      total_levels: 2,
      items: [parent],
    };
    mockApi.explodeBOM.mockResolvedValue(exploded);
    renderTab(makeBom('released', [parent]), jest.fn());
    fireEvent.click(screen.getByRole('button', { name: 'Multi-Level' }));
    expect(await screen.findByRole('button', { name: 'Record change for item 30' })).toBeInTheDocument();
    // Expand the sub-assembly: its line belongs to BOM 77, so it has no action.
    const parentRow = screen.getByRole('button', { name: 'Record change for item 30' }).closest('tr') as HTMLElement;
    fireEvent.click(within(parentRow).getAllByRole('button')[0]);
    expect(await screen.findByText('TU-1000-A-51-1')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Record change for item 51-1' })).not.toBeInTheDocument();
  });
});
