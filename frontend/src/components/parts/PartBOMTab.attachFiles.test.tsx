/**
 * PartBOMTab — the "Attach files to BOM" button (Unit Change Log PR 3d): shown on draft AND
 * released BOMs for an uploader, hidden without upload permission or with no lines.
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

const makeBom = (status: BOM['status'], items: BOMItem[] = [line(101, 'WP-1001', { find_number: '10' })]): BOM => ({
  id: 10,
  part_id: 1,
  revision: 'A',
  bom_type: 'manufacturing',
  status,
  is_active: true,
  items,
});

const renderTab = (
  bom: BOM,
  canUpload: boolean,
  onBOMChanged: () => Promise<void> = jest.fn().mockResolvedValue(undefined),
  onDocumentsUploaded?: () => void
) =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <PartBOMTab
          part={part}
          bom={bom}
          onBOMChanged={onBOMChanged}
          canUpload={canUpload}
          onDocumentsUploaded={onDocumentsUploaded}
        />
      </ToastProvider>
    </MemoryRouter>
  );

beforeEach(() => {
  jest.clearAllMocks();
  (api.getDocumentTypes as jest.Mock).mockResolvedValue([]);
});

describe('PartBOMTab — Attach files to BOM', () => {
  it.each(['draft', 'released'] as const)('shows the button on a %s BOM for an uploader and opens the modal', status => {
    renderTab(makeBom(status), true);
    fireEvent.click(screen.getByRole('button', { name: 'Attach files to BOM' }));
    expect(screen.getByRole('dialog', { name: 'Attach files to BOM' })).toBeInTheDocument();
  });

  it('hides the button without upload permission', () => {
    renderTab(makeBom('released'), false);
    expect(screen.queryByRole('button', { name: 'Attach files to BOM' })).not.toBeInTheDocument();
  });

  it('hides the button on a BOM with no lines', () => {
    renderTab(makeBom('draft', []), true);
    expect(screen.queryByRole('button', { name: 'Attach files to BOM' })).not.toBeInTheDocument();
  });

  it('closing after an upload refreshes the BOM and the Documents tab', async () => {
    (api.getDocuments as jest.Mock).mockResolvedValue([]);
    (api.uploadDocument as jest.Mock).mockResolvedValue({ id: 5, document_number: 'DOC-0005', revision: 'A' });
    const onBOMChanged = jest.fn().mockResolvedValue(undefined);
    const onDocumentsUploaded = jest.fn();
    renderTab(makeBom('released'), true, onBOMChanged, onDocumentsUploaded);
    fireEvent.click(screen.getByRole('button', { name: 'Attach files to BOM' }));
    fireEvent.change(document.getElementById('bom-attach-files-input') as HTMLInputElement, {
      target: { files: [new File(['x'], 'ITEM 10.pdf')] },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Review matches' }));
    const upload = screen.getByRole('button', { name: 'Upload 1 file to 1 part' });
    await waitFor(() => expect(upload).toBeEnabled());
    fireEvent.click(upload);
    fireEvent.click(await screen.findByRole('button', { name: 'Upload' }));
    await screen.findByText('Uploaded');
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(screen.queryByRole('dialog', { name: 'Attach files to BOM' })).not.toBeInTheDocument();
    expect(onDocumentsUploaded).toHaveBeenCalledTimes(1);
    expect(onBOMChanged).toHaveBeenCalledTimes(1);
  });

  it('closing with nothing uploaded refreshes nothing', () => {
    const onBOMChanged = jest.fn().mockResolvedValue(undefined);
    const onDocumentsUploaded = jest.fn();
    renderTab(makeBom('draft'), true, onBOMChanged, onDocumentsUploaded);
    fireEvent.click(screen.getByRole('button', { name: 'Attach files to BOM' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog', { name: 'Attach files to BOM' })).not.toBeInTheDocument();
    expect(onDocumentsUploaded).not.toHaveBeenCalled();
    expect(onBOMChanged).not.toHaveBeenCalled();
  });
});
