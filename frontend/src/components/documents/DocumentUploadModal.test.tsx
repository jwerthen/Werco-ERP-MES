/**
 * DocumentUploadModal — the one upload form, in both of its modes.
 *
 * Unlocked (the Documents page): the part is required only for a part-bound type, "no part"
 * sends no `part_id`, and the form keeps its values across close / reopen until an upload
 * succeeds. Locked (a part's Documents tab): the picker is disabled on the tab's part, the id is
 * always sent (even when the part is not in the choice list), and it follows the page to another
 * part. In both, a server refusal (the 413 size cap, the 415 type allow-list, a 422) is shown
 * verbatim, the dialog stays open, and nothing reports success. Fictitious part numbers only.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import api from '../../services/api';
import { ToastProvider } from '../ui/Toast';
import { DocumentUploadModal, type DocumentUploadPartChoice } from './DocumentUploadModal';
import type { DocumentUploadResult } from '../../types/documentAccess';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { uploadDocument: jest.fn() },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const parts: DocumentUploadPartChoice[] = [
  { id: 7, part_number: 'ACME-100', name: 'Frame' },
  { id: 8, part_number: 'ACME-200', name: 'Bracket' },
];

const documentTypes = [
  { value: 'drawing', label: 'Drawing' },
  { value: 'procedure', label: 'Procedure' },
];

const saved: DocumentUploadResult = {
  id: 40,
  document_number: 'DOC-0040',
  revision: 'A',
  title: 'Flat pattern',
  access_level: 'standard',
  access_level_requested: 'standard',
  access_level_raised: false,
};

interface RenderOptions {
  lockedPartId?: number;
  partChoices?: DocumentUploadPartChoice[];
}

function Harness({
  open,
  lockedPartId,
  partChoices = parts,
  onClose,
  onUploaded,
}: RenderOptions & { open: boolean; onClose: () => void; onUploaded: () => void }) {
  return (
    <ToastProvider>
      <DocumentUploadModal
        open={open}
        onClose={onClose}
        parts={partChoices}
        documentTypes={documentTypes}
        lockedPartId={lockedPartId}
        onUploaded={onUploaded}
      />
    </ToastProvider>
  );
}

const renderModal = (options: RenderOptions = {}) => {
  const onClose = jest.fn();
  const onUploaded = jest.fn();
  const utils = render(<Harness open onClose={onClose} onUploaded={onUploaded} {...options} />);
  const rerender = (next: RenderOptions & { open?: boolean }) =>
    utils.rerender(
      <Harness open={next.open ?? true} onClose={onClose} onUploaded={onUploaded} {...options} {...next} />
    );
  return { onClose, onUploaded, rerender };
};

const dialog = () => screen.getByRole('dialog');
const partSelect = () => within(dialog()).getByRole('combobox', { name: /associated part/i });
const typeSelect = () => within(dialog()).getByRole('combobox', { name: /^type/i });
const titleInput = () => within(dialog()).getByRole('textbox', { name: /^title/i });

const fill = (title = 'Flat pattern', fileName = 'flat.pdf') => {
  const file = new File(['%PDF'], fileName, { type: 'application/pdf' });
  fireEvent.change(within(dialog()).getByLabelText(/^file/i), { target: { files: [file] } });
  fireEvent.change(titleInput(), { target: { value: title } });
  return file;
};

const submit = () => {
  const button = within(dialog()).getByRole('button', { name: /^upload$/i });
  fireEvent.submit(button.closest('form') as HTMLFormElement);
};

const sentForm = () => mockedApi.uploadDocument.mock.calls[0][0] as FormData;

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.uploadDocument.mockResolvedValue(saved);
});

describe('DocumentUploadModal — unlocked (Documents page)', () => {
  it('refuses a part-bound type without a part and calls nothing', async () => {
    const { onUploaded } = renderModal();
    expect(typeSelect()).toHaveValue('drawing');
    expect(partSelect()).toBeEnabled();
    fill();
    submit();
    expect(await within(dialog()).findByRole('alert')).toHaveTextContent(
      'Select the associated part before uploading this drawing so it can be found by part number.'
    );
    expect(mockedApi.uploadDocument).not.toHaveBeenCalled();
    expect(onUploaded).not.toHaveBeenCalled();
  });

  it('sends the chosen part and every form field', async () => {
    const { onClose, onUploaded } = renderModal();
    const file = fill();
    fireEvent.change(partSelect(), { target: { value: '8' } });
    fireEvent.change(within(dialog()).getByRole('textbox', { name: /^revision/i }), { target: { value: 'C' } });
    fireEvent.change(within(dialog()).getByRole('combobox', { name: /access level/i }), {
      target: { value: 'restricted' },
    });
    submit();

    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    const form = sentForm();
    expect(form.get('file')).toBe(file);
    expect(form.get('title')).toBe('Flat pattern');
    expect(form.get('document_type')).toBe('drawing');
    expect(form.get('revision')).toBe('C');
    expect(form.get('access_level')).toBe('restricted');
    expect(form.get('part_id')).toBe('8');
    await waitFor(() => expect(onUploaded).toHaveBeenCalledTimes(1));
    // The saved document reaches the caller (PR 4c preselects it in the record-change dialog).
    expect(onUploaded).toHaveBeenCalledWith(saved);
    expect(onClose).toHaveBeenCalled();
    expect(await screen.findByText('Document uploaded')).toBeInTheDocument();
  });

  it('sends no part_id for a company-wide type left without a part', async () => {
    renderModal();
    fireEvent.change(typeSelect(), { target: { value: 'procedure' } });
    expect(within(partSelect()).getByRole('option', { name: 'No part (company-wide document)' })).toBeInTheDocument();
    fill('Receiving procedure', 'receiving.docx');
    submit();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    expect(sentForm().has('part_id')).toBe(false);
    expect(sentForm().get('document_type')).toBe('procedure');
  });

  it('keeps entered values across close and reopen, and resets only after a successful upload', async () => {
    const { rerender } = renderModal();
    fireEvent.change(titleInput(), { target: { value: 'Half-typed title' } });
    rerender({ open: false });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    rerender({ open: true });
    expect(titleInput()).toHaveValue('Half-typed title');

    fill('Flat pattern');
    fireEvent.change(partSelect(), { target: { value: '7' } });
    submit();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    await screen.findByText('Document uploaded');
    rerender({ open: false });
    rerender({ open: true });
    expect(titleInput()).toHaveValue('');
    expect(partSelect()).toHaveValue('');
  });
});

describe('DocumentUploadModal — locked to a part (Part Detail Documents tab)', () => {
  it('shows the part disabled and always sends its id, skipping the client part check', async () => {
    const { onUploaded } = renderModal({ lockedPartId: 7 });
    expect(partSelect()).toBeDisabled();
    expect(partSelect()).toHaveDisplayValue('ACME-100 - Frame');
    fill();
    submit();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    expect(sentForm().get('part_id')).toBe('7');
    expect(sentForm().get('document_type')).toBe('drawing');
    await waitFor(() => expect(onUploaded).toHaveBeenCalledTimes(1));
  });

  it('sends the locked id even when the part is not in the choice list', async () => {
    renderModal({ lockedPartId: 9, partChoices: [] });
    expect(partSelect()).toHaveDisplayValue('Part #9');
    fill();
    submit();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    expect(sentForm().get('part_id')).toBe('9');
  });

  it('follows the page to another part without remounting', async () => {
    const { rerender } = renderModal({ lockedPartId: 7 });
    fill();
    rerender({ lockedPartId: 8 });
    expect(partSelect()).toHaveDisplayValue('ACME-200 - Bracket');
    // The half-filled form survives the move; only the part changes.
    expect(titleInput()).toHaveValue('Flat pattern');
    submit();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    expect(sentForm().get('part_id')).toBe('8');
  });

  it('announces a server-raised access level as a warning, not a plain success', async () => {
    mockedApi.uploadDocument.mockResolvedValue({
      ...saved,
      access_level: 'export_controlled',
      access_level_raised: true,
      access_level_raised_because: ['export_controlled_customer'],
    });
    const { onUploaded } = renderModal({ lockedPartId: 7 });
    fill();
    submit();
    expect(await screen.findByText(/uploaded as export-controlled, not standard/i)).toBeInTheDocument();
    expect(screen.queryByText('Document uploaded')).not.toBeInTheDocument();
    expect(onUploaded).toHaveBeenCalledTimes(1);
  });
});

describe('DocumentUploadModal — server refusals', () => {
  it.each([
    [413, 'File too large. Documents can be at most 50 MB.'],
    [415, 'This file type cannot be uploaded as a document.'],
  ])('shows the %i detail verbatim, keeps the dialog open and reports no success', async (status, detail) => {
    mockedApi.uploadDocument.mockRejectedValue({ response: { status, data: { detail } } });
    const { onClose, onUploaded } = renderModal({ lockedPartId: 7 });
    fill('Big scan', 'scan.pdf');
    submit();

    expect(await within(dialog()).findByRole('alert')).toHaveTextContent(detail);
    expect(onUploaded).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.queryByText('Document uploaded')).not.toBeInTheDocument();
    // The entries survive so the user can pick a different file and retry.
    expect(titleInput()).toHaveValue('Big scan');
    expect(within(dialog()).getByRole('button', { name: /^upload$/i })).toBeEnabled();
  });

  it('joins a 422 detail array into one message', async () => {
    mockedApi.uploadDocument.mockRejectedValue({
      response: { status: 422, data: { detail: [{ msg: 'title is required' }, { msg: 'revision is too long' }] } },
    });
    renderModal({ lockedPartId: 7 });
    fill();
    submit();
    expect(await within(dialog()).findByRole('alert')).toHaveTextContent('title is required; revision is too long');
  });
});

describe('DocumentUploadModal — refuses before sending what the server would refuse', () => {
  it('offers only the server allow-list in the file picker', () => {
    renderModal({ lockedPartId: 7 });
    const accept = within(dialog()).getByLabelText(/^file/i).getAttribute('accept') ?? '';
    expect(accept.split(',')).toEqual(expect.arrayContaining(['.pdf', '.step', '.xlsx']));
    expect(accept.split(',')).not.toContain('.exe');
  });

  it('refuses a disallowed type without uploading', async () => {
    const { onUploaded } = renderModal({ lockedPartId: 7 });
    fill('Installer', 'setup.exe');
    submit();
    expect(await within(dialog()).findByRole('alert')).toHaveTextContent(/This file type can't be uploaded/);
    expect(mockedApi.uploadDocument).not.toHaveBeenCalled();
    expect(onUploaded).not.toHaveBeenCalled();
  });

  it('refuses a file over the 50 MB cap without uploading', async () => {
    renderModal({ lockedPartId: 7 });
    const file = fill('Huge scan', 'scan.pdf');
    Object.defineProperty(file, 'size', { value: 50 * 1024 * 1024 + 1 });
    submit();
    expect(await within(dialog()).findByRole('alert')).toHaveTextContent(
      'File too large. Documents can be at most 50 MB.'
    );
    expect(mockedApi.uploadDocument).not.toHaveBeenCalled();
  });
});

describe('DocumentUploadModal — onBusyChange (PR 4c)', () => {
  it('reports the upload starting and ending, so a host form can wait for it', async () => {
    const onBusyChange = jest.fn();
    render(
      <ToastProvider>
        <DocumentUploadModal
          open
          onClose={jest.fn()}
          parts={parts}
          documentTypes={documentTypes}
          lockedPartId={7}
          onUploaded={jest.fn()}
          onBusyChange={onBusyChange}
        />
      </ToastProvider>
    );
    fill();
    submit();
    await waitFor(() => expect(onBusyChange).toHaveBeenLastCalledWith(false));
    expect(onBusyChange.mock.calls).toEqual([[true], [false]]);
  });
});
