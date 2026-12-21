import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import BatchReleasePreview from './BatchReleasePreview';
import api from '../../services/api';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    previewBatchRelease: jest.fn(),
    createBatchRelease: jest.fn(),
    getWorkCenters: jest.fn(),
    getBOMByPart: jest.fn(),
    listBatchReleaseEligibleUnits: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

beforeEach(() => {
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getBOMByPart.mockResolvedValue({ items: [] } as never);
  mockedApi.listBatchReleaseEligibleUnits.mockResolvedValue({ work_orders: [] });
});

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
    mockedApi.getWorkCenters.mockResolvedValue([]);
    mockedApi.getBOMByPart.mockResolvedValue({ items: [] } as never);
  });

  it('lists the grouped child and every unit job without overflowing the unit list', async () => {
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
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
    mockedApi.getWorkCenters.mockResolvedValue([]);
    mockedApi.getBOMByPart.mockResolvedValue({ items: [] } as never);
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
    const view = render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    await previewPart(7);
    expect(await screen.findByText('1 grouped child and 2 unit jobs for HSG.')).toBeInTheDocument();

    view.rerender(
      <MemoryRouter>
        <BatchReleasePreview partId={8} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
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
    const view = render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    await previewPart(7);
    view.rerender(
      <MemoryRouter>
        <BatchReleasePreview partId={8} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );

    await act(async () => {
      resolvePreview(resultFor(2));
    });
    expect(screen.queryByText('BRAKE')).not.toBeInTheDocument();
    expect(screen.queryByText('HSG')).not.toBeInTheDocument();
  });
});

describe('batch release create', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedApi.getWorkCenters.mockResolvedValue([]);
    mockedApi.getBOMByPart.mockResolvedValue({ items: [] } as never);
  });

  it('creates the previewed drafts and lists the new work order numbers', async () => {
    mockedApi.previewBatchRelease.mockResolvedValue(resultFor(2));
    mockedApi.createBatchRelease.mockResolvedValue({
      ...resultFor(2),
      batch_id: 9,
      work_orders: resultFor(2).work_orders.map((row, index) => ({
        ...row,
        id: 100 + index,
        work_order_number: `WO-BATCH-${index + 1}`,
        status: 'draft',
        work_order_type: row.role === 'batch_child' ? 'batch_pool' : 'production',
        part_number: row.part_number ?? 'BRK',
      })),
    });

    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    expect(await screen.findByText('BRAKE')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Create batch release' }));
    await waitFor(() => expect(mockedApi.createBatchRelease).toHaveBeenCalled());
    expect(mockedApi.createBatchRelease).toHaveBeenCalledWith(
      expect.objectContaining({ part_id: 7, batch_quantity: 2, unit_numbers: ['U-1', 'U-2'] })
    );
    expect(await screen.findByText('Created 3 draft work orders for HSG. Batch #9. Open a job below to review the drafts and release them together.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'WO-BATCH-1' })).toHaveAttribute('href', '/work-orders/100');
  });

  it('refuses a batch size above 20 before preview or fill', async () => {
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '21' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    expect(screen.getByLabelText('Unit numbers')).toHaveValue('');
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Batch size must be a whole number from 1 through 20.');
    expect(mockedApi.previewBatchRelease).not.toHaveBeenCalled();
  });

  it('clears the preview when the batch size changes before create', async () => {
    mockedApi.previewBatchRelease.mockResolvedValue(resultFor(2));
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    expect(await screen.findByText('BRAKE')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create batch release' })).toBeEnabled();

    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '4' } });
    expect(screen.queryByText('BRAKE')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create batch release' })).toBeDisabled();
    expect(mockedApi.createBatchRelease).not.toHaveBeenCalled();
  });

  it('ignores a preview that returns after the inputs changed', async () => {
    let resolvePreview: (value: ReturnType<typeof resultFor>) => void = () => undefined;
    mockedApi.previewBatchRelease.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvePreview = resolve;
        })
    );
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    await waitFor(() => expect(mockedApi.previewBatchRelease).toHaveBeenCalled());

    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '4' } });
    await act(async () => {
      resolvePreview(resultFor(2));
    });
    expect(screen.queryByText('BRAKE')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create batch release' })).toBeDisabled();
  });

  it('still shows a committed create after the inputs change', async () => {
    mockedApi.previewBatchRelease.mockResolvedValue(resultFor(2));
    let resolveCreate: (value: unknown) => void = () => undefined;
    mockedApi.createBatchRelease.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveCreate = resolve;
        })
    );
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    expect(await screen.findByText('BRAKE')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Create batch release' }));
    await waitFor(() => expect(mockedApi.createBatchRelease).toHaveBeenCalled());
    expect(screen.getByLabelText('Batch size')).toBeDisabled();

    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '4' } });
    await act(async () => {
      resolveCreate({
        ...resultFor(2),
        batch_id: 9,
        work_orders: resultFor(2).work_orders.map((row, index) => ({
          ...row,
          id: 100 + index,
          work_order_number: `WO-BATCH-${index + 1}`,
          status: 'draft',
          work_order_type: row.role === 'batch_child' ? 'batch_pool' : 'production',
          part_number: row.part_number ?? 'BRK',
        })),
      });
    });
    expect(
      await screen.findByText('Created 3 draft work orders for HSG. Batch #9. Open a job below to review the drafts and release them together.')
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'WO-BATCH-1' })).toHaveAttribute('href', '/work-orders/100');
    expect(mockedApi.createBatchRelease).toHaveBeenCalledTimes(1);
  });

  it('still shows a committed create after the parent fields change', async () => {
    mockedApi.previewBatchRelease.mockResolvedValue(resultFor(2));
    let resolveCreate: (value: unknown) => void = () => undefined;
    mockedApi.createBatchRelease.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveCreate = resolve;
        })
    );
    const view = render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    expect(await screen.findByText('BRAKE')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Create batch release' }));
    await waitFor(() => expect(mockedApi.createBatchRelease).toHaveBeenCalled());
    view.rerender(
      <MemoryRouter>
        <BatchReleasePreview partId={8} customerName="Other" customerPo="PO-2" dueDate="2026-12-20" />
      </MemoryRouter>
    );
    await act(async () => {
      resolveCreate({
        ...resultFor(2),
        batch_id: 9,
        work_orders: resultFor(2).work_orders.map((row, index) => ({
          ...row,
          id: 100 + index,
          work_order_number: `WO-BATCH-${index + 1}`,
          status: 'draft',
          work_order_type: row.role === 'batch_child' ? 'batch_pool' : 'production',
          part_number: row.part_number ?? 'BRK',
        })),
      });
    });
    expect(
      await screen.findByText('Created 3 draft work orders for HSG. Batch #9. Open a job below to review the drafts and release them together.')
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'WO-BATCH-1' })).toHaveAttribute('href', '/work-orders/100');

    view.rerender(
      <MemoryRouter>
        <BatchReleasePreview partId={9} customerName="Later" customerPo="PO-3" dueDate="2026-12-21" />
      </MemoryRouter>
    );
    expect(
      screen.getByText('Created 3 draft work orders for HSG. Batch #9. Open a job below to review the drafts and release them together.')
    ).toBeInTheDocument();
  });
});

describe('batch release group default work centers', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedApi.getWorkCenters.mockResolvedValue([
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
    mockedApi.getBOMByPart.mockResolvedValue({
      items: [{ release_mode: 'batch', release_group: 'BRAKE' }],
    });
    mockedApi.previewBatchRelease.mockResolvedValue(resultFor(2));
  });

  it('sends the chosen group default with the preview', async () => {
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    expect(await screen.findByLabelText('BRAKE default work center')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('BRAKE default work center'), { target: { value: '4' } });
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    await waitFor(() => expect(mockedApi.previewBatchRelease).toHaveBeenCalled());
    expect(mockedApi.previewBatchRelease).toHaveBeenCalledWith(
      expect.objectContaining({ group_work_centers: { BRAKE: 4 } })
    );
  });

  it('keeps the chosen group default when the parent customer fields change', async () => {
    const view = render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    expect(await screen.findByLabelText('BRAKE default work center')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('BRAKE default work center'), { target: { value: '4' } });
    view.rerender(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="Acme" customerPo="PO-9" dueDate="2026-12-20" />
      </MemoryRouter>
    );
    expect(screen.getByLabelText('BRAKE default work center')).toHaveValue('4');
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    await waitFor(() => expect(mockedApi.previewBatchRelease).toHaveBeenCalled());
    expect(mockedApi.previewBatchRelease).toHaveBeenCalledWith(
      expect.objectContaining({
        customer_name: 'Acme',
        customer_po: 'PO-9',
        due_date: '2026-12-20',
        group_work_centers: { BRAKE: 4 },
      })
    );
  });
});

describe('batch release attach existing draft units', () => {
  const eligible = [
    {
      id: 11,
      work_order_number: 'WO-20261208-001',
      unit_number: '1',
      customer_name: 'Miratech',
      customer_po: 'A040499',
      quantity_ordered: 1,
      status: 'draft',
      work_order_type: 'production',
      part_id: 7,
    },
    {
      id: 12,
      work_order_number: 'WO-20261208-002',
      unit_number: '2',
      customer_name: 'Miratech',
      customer_po: 'A040499',
      quantity_ordered: 1,
      status: 'draft',
      work_order_type: 'production',
      part_id: 7,
    },
  ];

  beforeEach(() => {
    jest.clearAllMocks();
    mockedApi.getWorkCenters.mockResolvedValue([]);
    mockedApi.getBOMByPart.mockResolvedValue({ items: [] } as never);
    mockedApi.listBatchReleaseEligibleUnits.mockResolvedValue({ work_orders: eligible });
    mockedApi.previewBatchRelease.mockResolvedValue({
      ...resultFor(2),
      work_orders: [
        resultFor(2).work_orders[0],
        {
          role: 'unit' as const,
          release_group: null,
          part_id: 7,
          part_number: 'HSG',
          quantity_ordered: 1,
          sequential_operations: true,
          unit_number: '1',
          work_order_id: 11,
          work_order_number: 'WO-20261208-001',
          operations: [],
        },
        {
          role: 'unit' as const,
          release_group: null,
          part_id: 7,
          part_number: 'HSG',
          quantity_ordered: 1,
          sequential_operations: true,
          unit_number: '2',
          work_order_id: 12,
          work_order_number: 'WO-20261208-002',
          operations: [],
        },
      ],
    });
  });

  it('filters and selects draft units, then previews with those ids', async () => {
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    fireEvent.click(screen.getByLabelText('Attach existing draft unit work orders'));
    expect(await screen.findByText('WO-20261208-001')).toBeInTheDocument();
    expect(screen.getByText('WO-20261208-002')).toBeInTheDocument();
    expect(screen.getAllByText('Miratech · A040499')).toHaveLength(2);
    expect(screen.queryByLabelText('Batch size')).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Find draft unit work orders'), { target: { value: 'A040499' } });
    await waitFor(() =>
      expect(mockedApi.listBatchReleaseEligibleUnits).toHaveBeenCalledWith({ part_id: 7, search: 'A040499' })
    );

    fireEvent.click(screen.getByLabelText('Select WO-20261208-001'));
    fireEvent.click(screen.getByLabelText('Select WO-20261208-002'));
    expect(screen.getByText('2 selected. Batch size is 2.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    await waitFor(() => expect(mockedApi.previewBatchRelease).toHaveBeenCalled());
    expect(mockedApi.previewBatchRelease).toHaveBeenCalledWith(
      expect.objectContaining({
        part_id: 7,
        batch_quantity: 2,
        unit_work_order_ids: [11, 12],
      })
    );
    expect(await screen.findByText('1 grouped child and 2 unit jobs for HSG.')).toBeInTheDocument();
    expect(screen.getAllByText('WO-20261208-001').length).toBeGreaterThan(1);
  });

  it('creates the grouped children and reports the attached units', async () => {
    mockedApi.createBatchRelease.mockResolvedValue({
      ...resultFor(2),
      batch_id: 9,
      work_orders: [
        {
          ...resultFor(2).work_orders[0],
          id: 100,
          work_order_number: 'WO-BATCH-1',
          status: 'draft',
          work_order_type: 'batch_pool',
          part_number: 'BRK',
        },
        {
          role: 'unit',
          release_group: null,
          part_id: 7,
          part_number: 'HSG',
          quantity_ordered: 1,
          sequential_operations: true,
          unit_number: '1',
          operations: [],
          id: 11,
          work_order_number: 'WO-20261208-001',
          status: 'draft',
          work_order_type: 'production',
        },
        {
          role: 'unit',
          release_group: null,
          part_id: 7,
          part_number: 'HSG',
          quantity_ordered: 1,
          sequential_operations: true,
          unit_number: '2',
          operations: [],
          id: 12,
          work_order_number: 'WO-20261208-002',
          status: 'draft',
          work_order_type: 'production',
        },
      ],
    });

    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    fireEvent.click(screen.getByLabelText('Attach existing draft unit work orders'));
    expect(await screen.findByText('WO-20261208-001')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Select WO-20261208-001'));
    fireEvent.click(screen.getByLabelText('Select WO-20261208-002'));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    expect(await screen.findByText('1 grouped child and 2 unit jobs for HSG.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Create batch release' }));
    await waitFor(() => expect(mockedApi.createBatchRelease).toHaveBeenCalled());
    expect(mockedApi.createBatchRelease).toHaveBeenCalledWith(
      expect.objectContaining({ unit_work_order_ids: [11, 12], batch_quantity: 2 })
    );
    expect(
      await screen.findByText(
        'Created 1 grouped child work order and attached 2 existing draft unit work orders for HSG. Batch #9. Open a job below to review the drafts and release them together.'
      )
    ).toBeInTheDocument();
  });

  it('clears the attached selection and reloads eligible units after create', async () => {
    mockedApi.listBatchReleaseEligibleUnits
      .mockResolvedValueOnce({ work_orders: eligible })
      .mockResolvedValue({ work_orders: [] });
    mockedApi.createBatchRelease.mockResolvedValue({
      ...resultFor(2),
      batch_id: 9,
      work_orders: [
        {
          ...resultFor(2).work_orders[0],
          id: 100,
          work_order_number: 'WO-BATCH-1',
          status: 'draft',
          work_order_type: 'batch_pool',
          part_number: 'BRK',
        },
      ],
    });

    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    fireEvent.click(screen.getByLabelText('Attach existing draft unit work orders'));
    expect(await screen.findByText('WO-20261208-001')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Select WO-20261208-001'));
    fireEvent.click(screen.getByLabelText('Select WO-20261208-002'));
    expect(screen.getByText('2 selected. Batch size is 2.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    expect(await screen.findByText('1 grouped child and 2 unit jobs for HSG.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Create batch release' }));
    await waitFor(() => expect(mockedApi.createBatchRelease).toHaveBeenCalled());
    expect(await screen.findByText('0 selected. Batch size is 0.')).toBeInTheDocument();
    await waitFor(() => expect(mockedApi.listBatchReleaseEligibleUnits.mock.calls.length).toBeGreaterThan(1));
    expect(screen.queryByLabelText('Select WO-20261208-001')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Select WO-20261208-002')).not.toBeInTheDocument();

    fireEvent.click(screen.getByLabelText('Create new unit work orders'));
    fireEvent.click(screen.getByLabelText('Attach existing draft unit work orders'));
    expect(await screen.findByText('0 selected. Batch size is 0.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    expect(await screen.findByText('Select from 1 through 20 draft unit work orders.')).toBeInTheDocument();
    expect(mockedApi.previewBatchRelease).toHaveBeenCalledTimes(1);
  });
});

describe('batch release preview warnings and BOM load', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedApi.getWorkCenters.mockResolvedValue([]);
    mockedApi.getBOMByPart.mockResolvedValue({ items: [] } as never);
    mockedApi.listBatchReleaseEligibleUnits.mockResolvedValue({ work_orders: [] });
  });

  it('shows a BOM load error instead of silently dropping release groups', async () => {
    mockedApi.getBOMByPart.mockRejectedValue({ response: { status: 500 } });
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load BOM release groups for this part.');
  });

  it('treats a missing active BOM as no release groups', async () => {
    mockedApi.getBOMByPart.mockRejectedValue({ response: { status: 404 } });
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    await waitFor(() => expect(mockedApi.getBOMByPart).toHaveBeenCalledWith(7));
    await waitFor(() =>
      expect(screen.queryByText('Could not load BOM release groups for this part.')).not.toBeInTheDocument()
    );
    expect(screen.queryByLabelText(/default work center/)).not.toBeInTheDocument();
  });

  it('loads BOM release groups through the API instance', async () => {
    mockedApi.getBOMByPart.mockImplementation(function (this: unknown) {
      if (this !== mockedApi) {
        return Promise.reject(new TypeError("Cannot read properties of undefined (reading 'api')"));
      }
      return Promise.resolve({
        items: [{ release_mode: 'batch', release_group: 'BRAKE' }],
      } as never);
    });
    mockedApi.getWorkCenters.mockResolvedValue([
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
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    expect(await screen.findByLabelText('BRAKE default work center')).toBeInTheDocument();
    expect(mockedApi.getBOMByPart).toHaveBeenCalledWith(7);
  });

  it('lists blockers first and collapses routine notices', async () => {
    mockedApi.previewBatchRelease.mockResolvedValue({
      ...resultFor(2),
      warnings: [
        { code: 'unset_make_line', message: 'Line 50 is unset.' },
        { code: 'dead_component', message: 'Batch line 10 names a component that is deleted.' },
        { code: 'synthesized_operation', message: 'BRK has no released routing.' },
      ],
    });
    render(
      <MemoryRouter>
        <BatchReleasePreview partId={7} customerName="" customerPo="" dueDate="" />
      </MemoryRouter>
    );
    fireEvent.change(screen.getByLabelText('Batch size'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Unit number prefix'), { target: { value: 'U' } });
    fireEvent.click(screen.getByRole('button', { name: 'Fill unit numbers' }));
    fireEvent.click(screen.getByRole('button', { name: 'Preview batch release' }));
    expect(await screen.findByText('Batch line 10 names a component that is deleted.')).toBeInTheDocument();
    expect(screen.getByLabelText('Batch release blockers')).toHaveTextContent(
      'Batch line 10 names a component that is deleted.'
    );
    expect(screen.getByText('2 routine notices')).toBeInTheDocument();
    expect(screen.getByText('Line 50 is unset.')).not.toBeVisible();
    fireEvent.click(screen.getByText('2 routine notices'));
    expect(screen.getByText('Line 50 is unset.')).toBeVisible();
    expect(screen.getByText('BRK has no released routing.')).toBeVisible();
  });
});
