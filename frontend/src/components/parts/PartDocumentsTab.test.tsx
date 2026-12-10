/**
 * PartDocumentsTab — the part's documents, latest visible revision only, opened by id, with an
 * upload form locked to the part.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import api from '../../services/api';
import { ToastProvider } from '../ui/Toast';
import { PartDocumentsTab, type PartDocumentRow } from './PartDocumentsTab';
import { Part } from '../../types';
import type { DocumentUploadResult } from '../../types/documentAccess';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getDocuments: jest.fn(),
    getDocumentTypes: jest.fn(),
    uploadDocument: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const part: Part = {
  id: 7,
  part_number: 'ACME-100',
  name: 'Frame',
  part_type: 'manufactured',
  status: 'active',
  revision: 'B',
  unit_of_measure: 'EA',
  is_critical: false,
  requires_inspection: false,
  backflush_components: false,
  is_active: true,
  standard_cost: 0,
  version: 1,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const drawing: PartDocumentRow = {
  id: 31,
  document_number: 'DOC-0031',
  revision: 'C',
  title: 'Frame drawing',
  document_type: 'drawing',
  file_name: 'acme-100.pdf',
  created_at: '2026-03-01T15:00:00Z',
  access_level: 'standard',
};

const renderTab = (canUpload = true, onOpenDocument = jest.fn()) => {
  render(
    <ToastProvider>
      <PartDocumentsTab part={part} canUpload={canUpload} onOpenDocument={onOpenDocument} />
    </ToastProvider>
  );
  return { onOpenDocument };
};

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getDocuments.mockResolvedValue([drawing]);
  mockedApi.getDocumentTypes.mockResolvedValue([
    { value: 'drawing', label: 'Drawing' },
    { value: 'cad', label: 'Cad' },
  ]);
});

describe('PartDocumentsTab', () => {
  it('lists the latest visible revision of each document and opens one by id', async () => {
    const { onOpenDocument } = renderTab();
    expect((await screen.findAllByText('DOC-0031')).length).toBeGreaterThan(0);
    expect(mockedApi.getDocuments).toHaveBeenCalledWith({ part_id: 7, latest_only: true, limit: 200 });

    fireEvent.click(screen.getAllByText('Frame drawing')[0]);
    expect(onOpenDocument).toHaveBeenCalledWith(31);
  });

  it('shows an error state with retry when the list fails', async () => {
    mockedApi.getDocuments.mockRejectedValueOnce(new Error('boom'));
    renderTab();
    fireEvent.click(await screen.findByRole('button', { name: /retry/i }));
    expect((await screen.findAllByText('DOC-0031')).length).toBeGreaterThan(0);
    expect(mockedApi.getDocuments).toHaveBeenCalledTimes(2);
  });

  it('hides upload without the upload permission and reads no type list', async () => {
    mockedApi.getDocuments.mockResolvedValue([]);
    renderTab(false);
    expect(await screen.findByText('No documents')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /upload document/i })).not.toBeInTheDocument();
    expect(mockedApi.getDocumentTypes).not.toHaveBeenCalled();
  });

  it('uploads locked to the part, announces a raised access level and re-reads the list', async () => {
    const saved: DocumentUploadResult = {
      id: 40,
      document_number: 'DOC-0040',
      revision: 'A',
      title: 'Flat pattern',
      access_level: 'export_controlled',
      access_level_requested: 'standard',
      access_level_raised: true,
      access_level_raised_because: ['export_controlled_customer'],
    };
    mockedApi.uploadDocument.mockResolvedValue(saved);
    renderTab();
    await screen.findAllByText('DOC-0031');

    fireEvent.click(screen.getAllByRole('button', { name: /upload document/i })[0]);
    const dialog = await screen.findByRole('dialog');
    const partSelect = within(dialog).getByRole('combobox', { name: /associated part/i });
    expect(partSelect).toBeDisabled();
    expect(partSelect).toHaveDisplayValue('ACME-100 - Frame');

    const file = new File(['%PDF'], 'flat.pdf', { type: 'application/pdf' });
    fireEvent.change(within(dialog).getByLabelText(/^file/i), { target: { files: [file] } });
    fireEvent.change(within(dialog).getByRole('textbox', { name: /^title/i }), { target: { value: 'Flat pattern' } });
    const submit = within(dialog).getByRole('button', { name: /^upload$/i });
    fireEvent.submit(submit.closest('form') as HTMLFormElement);

    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    const form = mockedApi.uploadDocument.mock.calls[0][0] as FormData;
    expect(form.get('part_id')).toBe('7');
    expect(form.get('title')).toBe('Flat pattern');
    expect(form.get('file')).toBe(file);

    expect(await screen.findByText(/uploaded as export-controlled, not standard/i)).toBeInTheDocument();
    await waitFor(() => expect(mockedApi.getDocuments).toHaveBeenCalledTimes(2));
  });

  it('keeps the newest list when an older read answers last', async () => {
    let resolveFirst: (rows: PartDocumentRow[]) => void = () => undefined;
    mockedApi.getDocuments
      .mockImplementationOnce(() => new Promise(resolve => (resolveFirst = resolve)))
      .mockResolvedValueOnce([{ ...drawing, id: 32, document_number: 'DOC-0032' }]);
    const view = render(
      <ToastProvider>
        <PartDocumentsTab part={part} canUpload={false} onOpenDocument={jest.fn()} reloadKey={0} />
      </ToastProvider>
    );
    view.rerender(
      <ToastProvider>
        <PartDocumentsTab part={part} canUpload={false} onOpenDocument={jest.fn()} reloadKey={1} />
      </ToastProvider>
    );
    expect((await screen.findAllByText('DOC-0032')).length).toBeGreaterThan(0);
    resolveFirst([drawing]);
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(screen.queryByText('DOC-0031')).not.toBeInTheDocument();
    expect(screen.getAllByText('DOC-0032').length).toBeGreaterThan(0);
  });
});
