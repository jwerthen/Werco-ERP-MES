/**
 * Part BOM tab — release columns and the new-line suggestion.
 *
 * The suggestion is only a starting value. A manufactured component stays unset.
 * Hardware and a purchased part start on Skip. An explicit Batch choice is kept.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PartBOMTab } from './PartBOMTab';
import { ToastProvider } from '../ui';
import { Part } from '../../types';
import { BOM, BOMItem } from '../../types/engineering';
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
    getWorkCenters: jest.fn(),
    releaseBOM: jest.fn(),
    unreleaseBOM: jest.fn(),
    updateBOMItem: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const part: Part = {
  id: 1,
  version: 1,
  part_number: 'M3-HSG',
  revision: 'A',
  name: 'Housing',
  part_type: 'assembly',
  unit_of_measure: 'each',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: false,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const line = (overrides: Partial<BOMItem> = {}): BOMItem => ({
  id: 10,
  bom_id: 4,
  component_part_id: 20,
  item_number: 10,
  quantity: 1,
  item_type: 'make',
  line_type: 'component',
  unit_of_measure: 'each',
  scrap_factor: 0,
  is_optional: false,
  is_alternate: false,
  component_part: {
    id: 20,
    part_number: 'M3-PLATE',
    name: 'Brake plate',
    revision: 'A',
    part_type: 'manufactured',
  },
  ...overrides,
});

const bom: BOM = {
  id: 4,
  part_id: 1,
  revision: 'A',
  bom_type: 'manufacturing',
  status: 'draft',
  is_active: true,
  items: [
    line({ release_mode: 'batch', release_group: 'BRAKE', work_center_id: 4 }),
    line({
      id: 11,
      item_number: 20,
      component_part_id: 21,
      line_type: 'hardware',
      item_type: 'buy',
      component_part: {
        id: 21,
        part_number: 'M3-BOLT',
        name: 'Bolt',
        revision: 'A',
        part_type: 'purchased',
      },
    }),
  ],
};

const manufactured: Part = {
  id: 30,
  version: 1,
  part_number: 'M3-BLANK',
  revision: 'A',
  name: 'Laser blank',
  part_type: 'manufactured',
  unit_of_measure: 'each',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: false,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const purchased: Part = { ...manufactured, id: 31, part_number: 'M3-BUY', name: 'Bought plate', part_type: 'purchased' };

const renderTab = () =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <PartBOMTab part={part} bom={bom} onBOMChanged={jest.fn().mockResolvedValue(undefined)} />
      </ToastProvider>
    </MemoryRouter>
  );

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getDocumentTypes.mockResolvedValue([]);
  mockApi.getParts.mockResolvedValue([manufactured, purchased]);
  mockApi.getWorkCenters.mockResolvedValue([
    {
      id: 4,
      version: 1,
      code: 'BRK-01',
      name: 'Press brake',
      work_center_type: 'brake',
      hourly_rate: 0,
      capacity_hours_per_day: 8,
      efficiency_factor: 1,
      is_active: true,
      current_status: 'available',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    },
  ]);
  mockApi.addBOMItem.mockResolvedValue({});
});

describe('PartBOMTab release columns', () => {
  it('shows Batch and the group, and a dash when the line is unset', async () => {
    renderTab();
    const brake = screen.getByText('M3-PLATE').closest('tr') as HTMLElement;
    expect(brake).toHaveTextContent('Batch');
    expect(brake).toHaveTextContent('BRAKE');
    await waitFor(() => expect(brake).toHaveTextContent('BRK-01'));
    const bolt = screen.getByText('M3-BOLT').closest('tr') as HTMLElement;
    expect(bolt).toHaveTextContent('—');
    expect(bolt).not.toHaveTextContent('Skip');
  });

  it('shows each line’s mark on the multi-level view', async () => {
    mockApi.explodeBOM.mockResolvedValue({
      bom_id: 4,
      part_id: 1,
      part_number: 'M3-HSG',
      part_name: 'Housing',
      revision: 'A',
      total_levels: 2,
      items: [
        line({
          release_mode: 'batch',
          release_group: 'BRAKE',
          children: [
            line({
              id: 12,
              bom_id: 8,
              level: 1,
              release_mode: 'skip',
              component_part: {
                id: 22,
                part_number: 'M3-BLANK',
                name: 'Laser blank',
                revision: 'A',
                part_type: 'manufactured',
              },
            }),
          ],
        }),
      ],
    });
    renderTab();
    fireEvent.click(screen.getByRole('button', { name: 'Multi-Level' }));
    const plate = await screen.findByText('M3-PLATE');
    const plateRow = plate.closest('tr') as HTMLElement;
    expect(plateRow).toHaveTextContent('Batch');
    expect(plateRow).toHaveTextContent('BRAKE');
    fireEvent.click(plateRow.querySelector('button') as HTMLButtonElement);
    const blank = await screen.findByText('M3-BLANK');
    expect(blank.closest('tr')).toHaveTextContent('Skip');
  });

  it('suggests skip for hardware and a purchased part, and leaves a laser blank unset', async () => {
    renderTab();
    fireEvent.click(screen.getByRole('button', { name: 'Add Item' }));
    await waitFor(() => expect(mockApi.getParts).toHaveBeenCalled());

    fireEvent.change(screen.getByPlaceholderText(/search by part number/i), { target: { value: 'M3' } });
    fireEvent.click(screen.getByRole('button', { name: /M3-BLANK/ }));
    expect((screen.getByLabelText(/^release$/i) as HTMLSelectElement).value).toBe('');

    fireEvent.change(screen.getByLabelText(/^line type/i), { target: { value: 'hardware' } });
    expect((screen.getByLabelText(/^release$/i) as HTMLSelectElement).value).toBe('skip');

    fireEvent.change(screen.getByPlaceholderText(/search by part number/i), { target: { value: 'M3' } });
    fireEvent.click(screen.getByRole('button', { name: /M3-BUY/ }));
    expect((screen.getByLabelText(/^release$/i) as HTMLSelectElement).value).toBe('skip');

    fireEvent.change(screen.getByLabelText(/^release$/i), { target: { value: 'batch' } });
    fireEvent.change(screen.getByLabelText(/release group/i), { target: { value: 'ROLL' } });
    fireEvent.change(screen.getByLabelText(/^line type/i), { target: { value: 'component' } });
    expect((screen.getByLabelText(/^release$/i) as HTMLSelectElement).value).toBe('batch');

    const dialog = screen.getByRole('dialog');
    fireEvent.click(dialog.querySelector('button[type="submit"]') as HTMLButtonElement);
    await waitFor(() => expect(mockApi.addBOMItem).toHaveBeenCalled());
    expect(mockApi.addBOMItem).toHaveBeenCalledWith(
      4,
      expect.objectContaining({
        component_part_id: 31,
        item_type: 'buy',
        line_type: 'component',
        release_mode: 'batch',
        release_group: 'ROLL',
      })
    );
  });
});
