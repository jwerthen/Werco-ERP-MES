/**
 * BOM bulk-tag selection is page state. Switching BOMs must drop the previous
 * line ids so Tag cannot submit ids that are not on the current BOM.
 */

import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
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
    bulkTagBOMItems: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const line = (id: number, bomId: number, partNumber: string) => ({
  id,
  bom_id: bomId,
  component_part_id: id + 100,
  item_number: 10,
  quantity: 1,
  item_type: 'buy',
  line_type: 'component',
  unit_of_measure: 'each',
  scrap_factor: 0,
  lead_time_offset: 0,
  is_optional: false,
  is_alternate: false,
  component_part: {
    id: id + 100,
    part_number: partNumber,
    name: `${partNumber} name`,
    revision: '0',
    part_type: 'purchased',
  },
});

const BOM_A = {
  id: 5,
  part_id: 1,
  revision: '1',
  bom_type: 'standard',
  status: 'draft',
  is_active: false,
  part: { id: 1, part_number: 'ZZ-100-TEST-A', name: 'Assembly A', revision: '1', part_type: 'assembly' },
  items: [line(11, 5, 'ZZ-201-TEST-C')],
};

const BOM_B = {
  id: 6,
  part_id: 2,
  revision: '1',
  bom_type: 'standard',
  status: 'draft',
  is_active: false,
  part: { id: 2, part_number: 'ZZ-110-TEST-B', name: 'Assembly B', revision: '1', part_type: 'assembly' },
  items: [line(22, 6, 'ZZ-202-TEST-D')],
};

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getBOMs.mockResolvedValue([BOM_A, BOM_B] as never);
  mockApi.getParts.mockResolvedValue([]);
  mockApi.getBOM.mockImplementation(async (id: number) => (id === 6 ? BOM_B : BOM_A) as never);
});

it('clears selected line ids when the planner opens another BOM', async () => {
  render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/bom?id=5']}>
        <BOMPage />
      </MemoryRouter>
    </ToastProvider>
  );

  fireEvent.click(await screen.findByLabelText('Select ZZ-201-TEST-C'));
  fireEvent.change(screen.getByLabelText('BOM line tags'), { target: { value: 'KIT' } });
  expect(screen.getByRole('button', { name: /tag 1 selected/i })).toBeEnabled();

  fireEvent.click(screen.getByRole('button', { name: /ZZ-110-TEST-B/i }));
  await waitFor(() => {
    expect(screen.getByLabelText('Select ZZ-202-TEST-D')).not.toBeChecked();
  });
  expect(screen.getByRole('button', { name: /^tag selected$/i })).toBeDisabled();
  expect(mockApi.bulkTagBOMItems).not.toHaveBeenCalled();
});
