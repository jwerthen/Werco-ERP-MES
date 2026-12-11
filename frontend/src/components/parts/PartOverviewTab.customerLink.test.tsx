/**
 * PartOverviewTab — Unit Change Log PR 1.
 *
 * A part linked to a customer record (customer_id set) has its customer name written from
 * that record, and PUT /parts/{id} refuses a changed name 422. The Overview tab therefore
 * shows the name read-only for a linked part and keeps the inline edit for free text only.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { PartOverviewTab } from './PartOverviewTab';
import { ToastProvider } from '../ui';
import { Part } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { updatePart: jest.fn() },
}));

const part = (overrides: Partial<Part> = {}): Part => ({
  id: 501,
  version: 3,
  part_number: 'UNIT-100-A',
  revision: 'B',
  name: 'Bracket',
  part_type: 'manufactured',
  unit_of_measure: 'EA',
  standard_cost: 0,
  is_critical: false,
  requires_inspection: true,
  backflush_components: false,
  is_active: true,
  status: 'active',
  customer_name: 'ACME Aero',
  customer_id: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  ...overrides,
});

const renderTab = (p: Part) =>
  render(
    <ToastProvider>
      <PartOverviewTab part={p} onPartUpdated={jest.fn()} />
    </ToastProvider>
  );

describe('PartOverviewTab customer field', () => {
  it('offers the inline edit for an unlinked free-text customer', () => {
    renderTab(part());
    expect(screen.getByTitle('Edit Customer')).toBeInTheDocument();
  });

  it('shows a linked customer read-only and points at Edit Part', () => {
    renderTab(part({ customer_id: 11 }));
    expect(screen.getByText('ACME Aero')).toBeInTheDocument();
    expect(screen.getByText(/linked; change on edit part/i)).toBeInTheDocument();
    expect(screen.queryByTitle('Edit Customer')).not.toBeInTheDocument();
    expect(screen.getByTitle('Edit Customer Part #')).toBeInTheDocument();
  });
});
