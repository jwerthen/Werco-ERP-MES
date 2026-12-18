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
  default: { updateBOMItem: jest.fn() },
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
});

describe('BOMItemEditor release mark', () => {
  it('keeps an existing unset line unset instead of suggesting skip', async () => {
    renderEditor(item());
    const release = screen.getByLabelText(/^release$/i) as HTMLSelectElement;
    expect(release.value).toBe('');
    expect(Array.from(release.options).map(option => option.text)).toEqual(['Not set', 'Batch', 'Skip']);
    save();
    await waitFor(() => expect(mockApi.updateBOMItem).toHaveBeenCalled());
    expect(mockApi.updateBOMItem.mock.calls[0][1]).toMatchObject({ release_mode: null, release_group: null });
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
