import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import BatchReleasePreview from './BatchReleasePreview';
import api from '../../services/api';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    previewBatchRelease: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

function resultFor(n: number) {
  return {
    part_id: 7,
    part_number: 'HSG',
    batch_quantity: n,
    customer_po: null,
    due_date: null,
    customer_name: null,
    warnings: [],
    work_orders: [
      {
        role: 'batch_child' as const,
        release_group: 'BRAKE',
        part_id: null,
        part_number: null,
        quantity_ordered: n,
        sequential_operations: false,
        unit_number: null,
        operations: [
          {
            name: 'BRK - Brake',
            part_number: 'BRK',
            component_part_id: 2,
            component_quantity: 2 * n,
            work_center_id: 1,
            work_center_name: 'Brake',
            sequence: 10,
          },
        ],
      },
      ...Array.from({ length: n }, (_, index) => ({
        role: 'unit' as const,
        release_group: null,
        part_id: 7,
        part_number: 'HSG',
        quantity_ordered: 1,
        sequential_operations: true,
        unit_number: `U-${index + 1}`,
        operations: [],
      })),
    ],
  };
}

describe.each([2, 4, 20])('batch release preview for N=%s', (n) => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedApi.previewBatchRelease.mockResolvedValue(resultFor(n));
  });

  it('lists the grouped child and every unit job without overflowing the unit list', async () => {
    render(<BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />);
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: String(n) } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));

    await waitFor(() => expect(mockedApi.previewBatchRelease).toHaveBeenCalled());
    expect(mockedApi.previewBatchRelease).toHaveBeenCalledWith(
      expect.objectContaining({
        part_id: 7,
        batch_quantity: n,
        unit_numbers: Array.from({ length: n }, (_, index) => `U-${index + 1}`),
      })
    );
    expect(await screen.findByText('BRAKE')).toBeInTheDocument();
    expect(screen.getByText(String(2 * n))).toBeInTheDocument();
    expect(screen.getByText(`1 grouped child and ${n} unit jobs for HSG.`)).toBeInTheDocument();
    expect(screen.getByText(`U-${n}`)).toBeInTheDocument();
    expect(screen.getByText(`U-${n}`).closest('div')).toHaveClass('max-h-80');
  });
});
