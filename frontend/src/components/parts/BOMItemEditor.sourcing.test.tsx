/**
 * BOMItemEditor — the Sourcing select and Splice group field (Unit Change Log PR 1).
 *
 * The editor PUTs the whole editable form, so it must carry the line's LOADED sourcing
 * (never reset a customer-supplied line to in-house on an unrelated edit), send a changed
 * sourcing, and send a blank splice group as null rather than an empty-string group.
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
  quantity: 2,
  line_type: 'component',
  scrap_factor: 0,
  find_number: '27-1',
  component_part: { part_number: 'UNIT-100-A', name: 'Splice plate' },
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
  mockApi.getWorkCenters.mockResolvedValue([]);
});

describe('BOMItemEditor sourcing + splice group', () => {
  it('offers the three sourcing values and defaults a legacy line to in-house', async () => {
    renderEditor(item());
    const select = screen.getByLabelText(/^sourcing/i) as HTMLSelectElement;
    expect(Array.from(select.options).map(o => o.value)).toEqual(['in_house', 'outsourced', 'customer_supplied']);
    expect(select.value).toBe('in_house');
    save();
    await waitFor(() => expect(mockApi.updateBOMItem).toHaveBeenCalled());
    expect(mockApi.updateBOMItem.mock.calls[0][1]).toMatchObject({ sourcing: 'in_house', splice_group: null });
  });

  it('keeps the loaded sourcing and splice group on an unrelated edit', async () => {
    renderEditor(item({ sourcing: 'customer_supplied', splice_group: '27' }));
    expect((screen.getByLabelText(/^sourcing/i) as HTMLSelectElement).value).toBe('customer_supplied');
    fireEvent.change(screen.getByLabelText(/^quantity/i), { target: { value: '3' } });
    save();
    await waitFor(() => expect(mockApi.updateBOMItem).toHaveBeenCalled());
    expect(mockApi.updateBOMItem).toHaveBeenCalledWith(
      77,
      expect.objectContaining({ quantity: 3, sourcing: 'customer_supplied', splice_group: '27' })
    );
  });

  it('sends a changed sourcing and a trimmed splice group', async () => {
    renderEditor(item());
    fireEvent.change(screen.getByLabelText(/^sourcing/i), { target: { value: 'outsourced' } });
    fireEvent.change(screen.getByLabelText(/^splice group/i), { target: { value: ' 27 ' } });
    save();
    await waitFor(() => expect(mockApi.updateBOMItem).toHaveBeenCalled());
    expect(mockApi.updateBOMItem.mock.calls[0][1]).toMatchObject({ sourcing: 'outsourced', splice_group: '27' });
  });

  it('shows the server refusal and keeps the dialog open', async () => {
    mockApi.updateBOMItem.mockRejectedValue({
      response: { data: { detail: 'Outsourced lines must be item type buy' } },
    });
    renderEditor(item());
    fireEvent.change(screen.getByLabelText(/^sourcing/i), { target: { value: 'outsourced' } });
    save();
    expect(await screen.findByText('Outsourced lines must be item type buy')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /save component/i })).toBeInTheDocument();
  });
});
