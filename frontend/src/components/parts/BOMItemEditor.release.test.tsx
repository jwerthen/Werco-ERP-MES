/**
 * BOMItemEditor — release mark (migration 149).
 *
 * An existing line opens as stored. Unset stays unset, including a buy or hardware
 * line. Batch requires a group. Skip does not send one.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { BOMItemEditor, EditableBOMItem } from './BOMItemEditor';
import api from '../../services/api';
import { ToastProvider } from '../ui';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { updateBOMItem: jest.fn(), getWorkCenters: jest.fn() },
}));

const mockApi = api as jest.Mocked<typeof api>;

const item = (overrides: Partial<EditableBOMItem> = {}): EditableBOMItem => ({
  id: 77,
  quantity: 1,
  line_type: 'hardware',
  scrap_factor: 0,
  component_part: { part_number: 'M3-BOLT', name: 'Bolt' },
  ...overrides,
});

const renderEditor = (editable: EditableBOMItem) =>
  render(
    <ToastProvider>
      <MemoryRouter>
        <BOMItemEditor item={editable} onClose={jest.fn()} onSaved={jest.fn().mockResolvedValue(undefined)} />
      </MemoryRouter>
    </ToastProvider>
  );

const save = () => fireEvent.click(screen.getByRole('button', { name: /save component/i }));

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.updateBOMItem.mockResolvedValue({});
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
});

describe('BOMItemEditor release mark', () => {
  it('keeps an existing unset line unset instead of suggesting skip', async () => {
    renderEditor(item());
    const release = screen.getByLabelText(/^release$/i) as HTMLSelectElement;
    expect(release.value).toBe('');
    expect(Array.from(release.options).map(option => option.text)).toEqual(['Not set', 'Batch', 'Skip']);
    save();
    await waitFor(() => expect(mockApi.updateBOMItem).toHaveBeenCalled());
    expect(mockApi.updateBOMItem.mock.calls[0][1]).toMatchObject({
      release_mode: null,
      release_group: null,
    });
    expect(mockApi.updateBOMItem.mock.calls[0][1]).not.toHaveProperty('work_center_id');
  });

  it('sends the selected work center on a batch line', async () => {
    renderEditor(item({ line_type: 'component', release_mode: 'batch', release_group: 'BRAKE' }));
    await waitFor(() => expect(screen.getByLabelText(/^work center$/i)).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText(/^work center$/i), { target: { value: '4' } });
    save();
    await waitFor(() => expect(mockApi.updateBOMItem).toHaveBeenCalled());
    expect(mockApi.updateBOMItem.mock.calls[0][1]).toMatchObject({
      release_mode: 'batch',
      release_group: 'BRAKE',
      work_center_id: 4,
    });
  });

  it('does not resend an unchanged work center on an unrelated edit', async () => {
    renderEditor(item({ line_type: 'component', work_center_id: 99 }));
    fireEvent.change(screen.getByLabelText(/^quantity/i), { target: { value: '2' } });
    save();
    await waitFor(() => expect(mockApi.updateBOMItem).toHaveBeenCalled());
    expect(mockApi.updateBOMItem.mock.calls[0][1]).toMatchObject({ quantity: 2 });
    expect(mockApi.updateBOMItem.mock.calls[0][1]).not.toHaveProperty('work_center_id');
  });

  it('keeps a loaded batch group on an unrelated edit', async () => {
    renderEditor(item({ line_type: 'component', release_mode: 'batch', release_group: 'BRAKE' }));
    expect((screen.getByLabelText(/^release$/i) as HTMLSelectElement).value).toBe('batch');
    expect((screen.getByLabelText(/release group/i) as HTMLInputElement).value).toBe('BRAKE');
    fireEvent.change(screen.getByLabelText(/^quantity/i), { target: { value: '2' } });
    save();
    await waitFor(() => expect(mockApi.updateBOMItem).toHaveBeenCalled());
    expect(mockApi.updateBOMItem).toHaveBeenCalledWith(
      77,
      expect.objectContaining({ quantity: 2, release_mode: 'batch', release_group: 'BRAKE' })
    );
  });

  it('refuses batch without a group and sends skip with no group', async () => {
    renderEditor(item({ line_type: 'component' }));
    fireEvent.change(screen.getByLabelText(/^release$/i), { target: { value: 'batch' } });
    save();
    expect(mockApi.updateBOMItem).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent(/release group/i);

    fireEvent.change(screen.getByLabelText(/^release$/i), { target: { value: 'skip' } });
    fireEvent.change(screen.getByLabelText(/release group/i), { target: { value: 'LASER' } });
    save();
    await waitFor(() => expect(mockApi.updateBOMItem).toHaveBeenCalled());
    expect(mockApi.updateBOMItem.mock.calls[0][1]).toMatchObject({ release_mode: 'skip', release_group: null });
  });
});
