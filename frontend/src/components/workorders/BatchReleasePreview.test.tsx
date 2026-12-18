import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import BatchReleasePreview, { MAX_BATCH_QUANTITY } from './BatchReleasePreview';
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

describe('batch release preview follows the selected part', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  async function previewPart(partId: number) {
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    await waitFor(() =>
      expect(mockedApi.previewBatchRelease).toHaveBeenCalledWith(expect.objectContaining({ part_id: partId }))
    );
  }

  it('clears the last result when the part changes', async () => {
    mockedApi.previewBatchRelease.mockResolvedValue(resultFor(2));
    const view = render(<BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />);
    await previewPart(7);
    expect(await screen.findByText('1 grouped child and 2 unit jobs for HSG.')).toBeInTheDocument();

    view.rerender(<BatchReleasePreview partId={8} customerName="" customerPo="" dueDate="" />);
    expect(screen.queryByText('1 grouped child and 2 unit jobs for HSG.')).not.toBeInTheDocument();
    expect(screen.queryByText('BRAKE')).not.toBeInTheDocument();
  });

  it('ignores a response that arrives after the part changed', async () => {
    let resolvePreview: (value: ReturnType<typeof resultFor>) => void = () => undefined;
    mockedApi.previewBatchRelease.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvePreview = resolve;
        })
    );
    const view = render(<BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />);
    await previewPart(7);
    view.rerender(<BatchReleasePreview partId={8} customerName="" customerPo="" dueDate="" />);

    await act(async () => {
      resolvePreview(resultFor(2));
    });
    expect(screen.queryByText('BRAKE')).not.toBeInTheDocument();
    expect(screen.queryByText('HSG')).not.toBeInTheDocument();
  });
});

describe('batch release preview caps the batch size', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it.each(['501', '1e10'])('refuses %s before filling labels or calling the preview', (value) => {
    render(<BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />);
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));

    expect(screen.getByRole('alert')).toHaveTextContent('Batch size must be a whole number from 1 through 500.');
    expect(screen.getByLabelText('Unit numbers')).toHaveValue('');

    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Batch size must be a whole number from 1 through 500.');
    expect(mockedApi.previewBatchRelease).not.toHaveBeenCalled();
  });

  it('does not show a late preview beside a batch-size error', async () => {
    let resolvePreview: (value: ReturnType<typeof resultFor>) => void = () => undefined;
    mockedApi.previewBatchRelease.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvePreview = resolve;
        })
    );
    render(<BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />);
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    await waitFor(() => expect(mockedApi.previewBatchRelease).toHaveBeenCalled());

    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '501' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Batch size must be a whole number from 1 through 500.');

    await act(async () => {
      resolvePreview(resultFor(2));
    });
    expect(screen.getByRole('alert')).toHaveTextContent('Batch size must be a whole number from 1 through 500.');
    expect(screen.queryByText('BRAKE')).not.toBeInTheDocument();
    expect(screen.queryByText('1 grouped child and 2 unit jobs for HSG.')).not.toBeInTheDocument();
  });

  it('still fills labels at the cap', () => {
    render(<BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />);
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: String(MAX_BATCH_QUANTITY) } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));

    const labels = (screen.getByLabelText('Unit numbers') as HTMLTextAreaElement).value.split('\n');
    expect(labels).toHaveLength(MAX_BATCH_QUANTITY);
    expect(labels[0]).toBe('U-1');
    expect(labels[MAX_BATCH_QUANTITY - 1]).toBe(`U-${MAX_BATCH_QUANTITY}`);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
