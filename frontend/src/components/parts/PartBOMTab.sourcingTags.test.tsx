/**
 * PartBOMTab — sourcing / splice-group chips on BOM rows (Unit Change Log PR 1).
 *
 * In-house is the default and renders no chip (rows stay dense); outsourced and
 * customer-supplied lines are tagged, and a splice piece names its find-number group.
 */
import React from 'react';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PartBOMTab } from './PartBOMTab';
import { ToastProvider } from '../ui';
import { Part } from '../../types';
import { BOM, BOMItem } from '../../types/engineering';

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
    getParts: jest.fn(),
    releaseBOM: jest.fn(),
    unreleaseBOM: jest.fn(),
    updateBOMItem: jest.fn(),
  },
}));

const part: Part = {
  id: 1,
  version: 1,
  part_number: 'UNIT-100-A',
  revision: 'A',
  name: 'Weldment Assembly',
  part_type: 'assembly',
  unit_of_measure: 'EA',
  standard_cost: 100,
  is_critical: false,
  requires_inspection: true,
  backflush_components: false,
  is_active: true,
  status: 'active',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const line = (id: number, partNumber: string, overrides: Partial<BOMItem>): BOMItem => ({
  id,
  bom_id: 10,
  component_part_id: id,
  item_number: id,
  quantity: 1,
  item_type: 'buy',
  line_type: 'component',
  unit_of_measure: 'EA',
  scrap_factor: 0,
  is_optional: false,
  is_alternate: false,
  component_part: { id, part_number: partNumber, name: `Name of ${partNumber}`, revision: 'A', part_type: 'purchased' },
  ...overrides,
});

const bom: BOM = {
  id: 10,
  part_id: 1,
  revision: 'A',
  bom_type: 'manufacturing',
  status: 'draft',
  is_active: true,
  items: [
    line(101, 'CMP-HOUSE', { sourcing: 'in_house' }),
    line(102, 'CMP-OUT', { sourcing: 'outsourced' }),
    line(103, 'CMP-CUST', { sourcing: 'customer_supplied', find_number: '27-1', splice_group: '27' }),
    line(104, 'CMP-LEGACY', {}),
  ],
};

const rowFor = (partNumber: string) => screen.getByText(partNumber).closest('tr') as HTMLElement;

it('tags non-default sourcing and splice pieces, and leaves in-house rows bare', () => {
  render(
    <ToastProvider>
      <MemoryRouter>
        <PartBOMTab part={part} bom={bom} onBOMChanged={jest.fn().mockResolvedValue(undefined)} />
      </MemoryRouter>
    </ToastProvider>
  );

  expect(within(rowFor('CMP-OUT')).getByText('Outsourced')).toBeInTheDocument();
  expect(within(rowFor('CMP-CUST')).getByText('Customer-supplied')).toBeInTheDocument();
  expect(within(rowFor('CMP-CUST')).getByText('Splice 27')).toBeInTheDocument();

  for (const pn of ['CMP-HOUSE', 'CMP-LEGACY']) {
    const row = rowFor(pn);
    expect(within(row).queryByText(/in-house|outsourced|customer-supplied/i)).not.toBeInTheDocument();
    expect(within(row).queryByText(/^Splice /)).not.toBeInTheDocument();
  }
});
