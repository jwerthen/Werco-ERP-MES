/**
 * BOMAttachFilesModal — "Attach files to BOM" (Unit Change Log PR 3d). All data is fictitious.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import api from '../../services/api';
import { BOMAttachFilesModal, documentTypeForFile } from './BOMAttachFilesModal';
import { BOM, BOMItem } from '../../types/engineering';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getDocuments: jest.fn(),
    getDocumentTypes: jest.fn(),
    uploadDocument: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

const line = (id: number, find: string, partNumber: string, revision: string, extra: Partial<BOMItem> = {}): BOMItem => ({
  id,
  bom_id: 10,
  component_part_id: 100 + id,
  item_number: id * 10,
  quantity: 1,
  item_type: 'make',
  line_type: 'component',
  unit_of_measure: 'EA',
  scrap_factor: 0,
  is_optional: false,
  is_alternate: false,
  find_number: find,
  component_part: { id: 100 + id, part_number: partNumber, name: `Name ${partNumber}`, revision, part_type: 'manufactured' },
  ...extra,
});

const ITEMS: BOMItem[] = [
  line(1, '10', 'WP-1001', 'B'),
  line(2, '20', 'ACME-100', 'C'),
  line(3, '27-1', 'ACME-271', 'A', { splice_group: '27' }),
  line(4, '27-2', 'ACME-272', 'A', { splice_group: '27' }),
];

const makeBom = (items: BOMItem[] = ITEMS, status: BOM['status'] = 'released'): BOM => ({
  id: 10,
  part_id: 1,
  revision: 'A',
  bom_type: 'manufacturing',
  status,
  is_active: true,
  items,
});

const file = (name: string, size = 12) => {
  const f = new File(['x'], name, { type: 'application/octet-stream' });
  Object.defineProperty(f, 'size', { value: size });
  return f;
};

const existingDoc = (overrides: Record<string, unknown> = {}) => ({
  id: 31,
  document_number: 'DOC-0031',
  revision: 'C',
  title: 'item 10',
  document_type: 'drawing',
  description: 'Base drawing',
  file_name: 'old.pdf',
  part_id: 101,
  work_order_id: null,
  vendor_id: null,
  access_level: 'restricted',
  ...overrides,
});

const uploaded = (id: number, extra: Record<string, unknown> = {}) => ({
  id,
  document_number: `DOC-0${id}`,
  revision: 'A',
  title: 't',
  access_level: 'standard',
  ...extra,
});

const httpError = (status: number, detail = `HTTP ${status}`, headers: Record<string, string> = {}) =>
  Object.assign(new Error(detail), { response: { status, data: { detail }, headers } });

const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
};

const renderModal = (bom: BOM = makeBom()) => {
  const onClose = jest.fn();
  const utils = render(<BOMAttachFilesModal bom={bom} onClose={onClose} />);
  return { ...utils, onClose };
};

const addFiles = (files: File[]) => {
  const input = document.getElementById('bom-attach-files-input') as HTMLInputElement;
  fireEvent.change(input, { target: { files } });
};

const toReview = () => fireEvent.click(screen.getByRole('button', { name: 'Review matches' }));

const uploadButton = () => screen.getByRole('button', { name: /^Upload \d+ files? to \d+ parts?$/ });

const sentForm = (call: number) => mockedApi.uploadDocument.mock.calls[call][0] as FormData;

const startUpload = async () => {
  await waitFor(() => expect(uploadButton()).toBeEnabled());
  fireEvent.click(uploadButton());
  fireEvent.click(await screen.findByRole('button', { name: 'Upload' }));
};

let confirmSpy: jest.SpyInstance;

beforeEach(() => {
  jest.clearAllMocks();
  // clearAllMocks keeps unconsumed mock*Once queues; reset so no test leaks into the next.
  mockedApi.uploadDocument.mockReset();
  mockedApi.getDocuments.mockReset();
  mockedApi.getDocumentTypes.mockResolvedValue([
    { value: 'drawing', label: 'Drawing' },
    { value: 'cad', label: 'CAD' },
    { value: 'other', label: 'Other' },
  ]);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.uploadDocument.mockImplementation(async () => uploaded(900));
  confirmSpy = jest.spyOn(window, 'confirm').mockReturnValue(true);
});

afterEach(() => {
  confirmSpy.mockRestore();
});

describe('BOMAttachFilesModal — add files', () => {
  it('refuses more than 50 files before building any row', () => {
    renderModal();
    addFiles(Array.from({ length: 51 }, (_, i) => file(`ITEM ${i}.dxf`)));
    expect(screen.getByRole('alert')).toHaveTextContent(/At most 50 files/);
    expect(screen.queryByRole('list', { name: 'Files to attach' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Review matches' })).toBeDisabled();
  });

  it('refuses oversize, empty and off-list files per row and accepts .docm', () => {
    renderModal();
    addFiles([
      file('big.pdf', 50 * 1024 * 1024 + 1),
      file('empty.dxf', 0),
      file('tool.exe'),
      file('notes.docm'),
      file('notes.docm'), // the same drop twice is one row
    ]);
    const list = screen.getByRole('list', { name: 'Files to attach' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(4);
    expect(within(list).getByText(/File too large/)).toBeInTheDocument();
    expect(within(list).getByText('This file is empty.')).toBeInTheDocument();
    expect(within(list).getByText(/can't be uploaded to the document library/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Review matches' })).toBeEnabled();
  });

  it('picks the document type by extension (owner default)', () => {
    expect(documentTypeForFile('A.PDF')).toBe('drawing');
    ['a.dxf', 'a.DWG', 'a.step', 'a.stp', 'a.igs', 'a.iges'].forEach(name => expect(documentTypeForFile(name)).toBe('cad'));
    expect(documentTypeForFile('a.docm')).toBe('other');
    expect(documentTypeForFile('noextension')).toBe('other');
  });
});

describe('BOMAttachFilesModal — review', () => {
  it('blocks Upload on an ambiguous row until a line is picked', async () => {
    renderModal();
    addFiles([file('ITEM 27.dxf')]);
    toReview();
    expect(uploadButton()).toBeDisabled();
    expect(screen.getByText(/split into 2 pieces/)).toBeInTheDocument();

    fireEvent.focus(screen.getByRole('combobox', { name: 'BOM line for ITEM 27.dxf' }));
    fireEvent.keyDown(screen.getByRole('combobox', { name: 'BOM line for ITEM 27.dxf' }), { key: 'ArrowDown' });
    fireEvent.click(await screen.findByRole('option', { name: /27-2 · ACME-272/ }));

    await waitFor(() => expect(uploadButton()).toBeEnabled());
    expect(mockedApi.getDocuments).toHaveBeenCalledWith({ part_id: 104, latest_only: true, limit: 200 }, expect.anything());
  });

  it('defaults a same-titled document (case-insensitive) to its next revision, note required, switchable', async () => {
    mockedApi.getDocuments.mockImplementation(async (params?: { part_id?: number }) =>
      params?.part_id === 101 ? [existingDoc()] : []
    );
    renderModal();
    addFiles([file('ITEM 10.pdf')]);
    toReview();

    const action = (await screen.findByRole('combobox', { name: 'Action for ITEM 10.pdf' })) as HTMLSelectElement;
    expect(action.value).toBe('rev:31');
    expect(screen.getByRole('option', { name: 'New revision of DOC-0031 (Rev C → D)' })).toBeInTheDocument();
    const revision = screen.getByRole('textbox', { name: 'Revision for ITEM 10.pdf' }) as HTMLInputElement;
    expect(revision.value).toBe('D');
    expect(screen.getByText('Enter a revision note.')).toBeInTheDocument();
    expect(uploadButton()).toBeDisabled();

    fireEvent.change(revision, { target: { value: 'E' } });
    expect(revision.value).toBe('E');
    fireEvent.change(screen.getByLabelText(/Revision note \(used by every/), { target: { value: 'Updated holes' } });
    await waitFor(() => expect(uploadButton()).toBeEnabled());

    fireEvent.change(action, { target: { value: 'new' } });
    expect((screen.getByRole('textbox', { name: 'Revision for ITEM 10.pdf' }) as HTMLInputElement).value).toBe('B');
    expect((screen.getByRole('textbox', { name: 'Title for ITEM 10.pdf' }) as HTMLInputElement).value).toBe('ITEM 10');
  });

  it('matches an existing document by file name, case-insensitively', async () => {
    mockedApi.getDocuments.mockResolvedValue([existingDoc({ title: 'Something else', file_name: 'wp-1001_base.STEP' })]);
    renderModal();
    addFiles([file('WP-1001_BASE.step')]);
    toReview();
    const action = (await screen.findByRole('combobox', { name: 'Action for WP-1001_BASE.step' })) as HTMLSelectElement;
    expect(action.value).toBe('rev:31');
  });

  it('checks each distinct component once', async () => {
    renderModal();
    addFiles([file('ITEM 10.pdf'), file('WP-1001.dxf'), file('ITEM 20.pdf')]);
    toReview();
    await waitFor(() => expect(uploadButton()).toBeEnabled());
    const parts = mockedApi.getDocuments.mock.calls.map(call => call[0]?.part_id).sort();
    expect(parts).toEqual([101, 102]);
  });

  it('invalidates and re-matches every row when bom.items reloads', async () => {
    const { rerender, onClose } = renderModal();
    addFiles([file('ITEM 10.pdf')]);
    toReview();
    await waitFor(() => expect(uploadButton()).toBeEnabled());

    // The reloaded BOM moved find 10 to another component.
    const reloaded = [line(1, '15', 'WP-1001', 'B'), line(5, '10', 'ACME-500', 'D')];
    rerender(<BOMAttachFilesModal bom={makeBom(reloaded)} onClose={onClose} />);

    expect(await screen.findByText(/every file was matched again/)).toBeInTheDocument();
    await waitFor(() => expect(mockedApi.getDocuments).toHaveBeenCalledWith(
      { part_id: 105, latest_only: true, limit: 200 },
      expect.anything()
    ));
    await waitFor(() => expect(uploadButton()).toBeEnabled());
    await startUpload();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    expect(sentForm(0).get('part_id')).toBe('105');
    expect(sentForm(0).get('revision')).toBe('D');
  });
});

describe('BOMAttachFilesModal — upload', () => {
  it('sends a fresh document to the frozen component with type, title, revision and keys', async () => {
    renderModal();
    addFiles([file('ITEM 20.pdf'), file('WP-1001_BASE.step')]);
    toReview();
    await startUpload();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(2));
    const forms = [sentForm(0), sentForm(1)];
    const pdf = forms.find(form => form.get('title') === 'ITEM 20')!;
    expect(pdf.get('part_id')).toBe('102');
    expect(pdf.get('document_type')).toBe('drawing');
    expect(pdf.get('revision')).toBe('C');
    expect(pdf.get('previous_revision_id')).toBeNull();
    const step = forms.find(form => form.get('title') === 'WP-1001_BASE')!;
    expect(step.get('document_type')).toBe('cad');
    expect(step.get('part_id')).toBe('101');
    forms.forEach(form => {
      expect(form.get('idempotency_key')).toMatch(UUID);
      expect(form.get('upload_batch_id')).toMatch(UUID);
    });
    expect(forms[0].get('idempotency_key')).not.toBe(forms[1].get('idempotency_key'));
    expect(forms[0].get('upload_batch_id')).toBe(forms[1].get('upload_batch_id'));
    expect(await screen.findAllByText('Uploaded')).toHaveLength(2);
  });

  it("sends a revision with the predecessor's type, links, title, access level and previous_revision_id", async () => {
    mockedApi.getDocuments.mockResolvedValue([existingDoc({ work_order_id: 77, document_type: 'cad' })]);
    renderModal();
    addFiles([file('ITEM 10.pdf')]);
    toReview();
    const note = await screen.findByRole('textbox', { name: 'Revision note for ITEM 10.pdf' });
    fireEvent.change(note, { target: { value: 'Moved a hole' } });
    await startUpload();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    const form = sentForm(0);
    expect(form.get('previous_revision_id')).toBe('31');
    expect(form.get('title')).toBe('item 10');
    expect(form.get('document_type')).toBe('cad');
    expect(form.get('part_id')).toBe('101');
    expect(form.get('work_order_id')).toBe('77');
    expect(form.get('vendor_id')).toBeNull();
    expect(form.get('access_level')).toBe('restricted');
    expect(form.get('revision')).toBe('D');
    expect(form.get('revision_notes')).toBe('Moved a hole');
  });

  it('shows "Uploaded" for a server-raised access level, without mentioning it', async () => {
    mockedApi.uploadDocument.mockResolvedValue(
      uploaded(5, { access_level: 'export_controlled', access_level_raised: true })
    );
    renderModal();
    addFiles([file('ITEM 20.pdf')]);
    toReview();
    await startUpload();
    expect(await screen.findByText('Uploaded')).toBeInTheDocument();
    expect(screen.queryByText(/export/i)).not.toBeInTheDocument();
  });

  it('runs at most two uploads at a time', async () => {
    const pending = Array.from({ length: 4 }, () => deferred<unknown>());
    let call = 0;
    mockedApi.uploadDocument.mockImplementation(() => pending[call++].promise);
    renderModal();
    addFiles([file('ITEM 10.pdf'), file('ITEM 20.pdf'), file('WP-1001.dxf'), file('ACME-100.dxf')]);
    toReview();
    await startUpload();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(2));
    await act(async () => {
      pending[0].resolve(uploaded(1));
    });
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(3));
    expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(3);
    await act(async () => {
      pending[1].resolve(uploaded(2));
      pending[2].resolve(uploaded(3));
    });
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(4));
    await act(async () => {
      pending[3].resolve(uploaded(4));
    });
    expect(await screen.findAllByText('Uploaded')).toHaveLength(4);
  });

  it('marks a 409 as a conflict and never retries it', async () => {
    mockedApi.getDocuments.mockResolvedValue([existingDoc()]);
    mockedApi.uploadDocument.mockRejectedValue(httpError(409, 'A newer revision exists'));
    renderModal();
    addFiles([file('ITEM 10.pdf')]);
    toReview();
    fireEvent.change(await screen.findByRole('textbox', { name: 'Revision note for ITEM 10.pdf' }), {
      target: { value: 'n' },
    });
    await startUpload();
    expect(await screen.findByText('Someone uploaded a newer revision. Refresh and re-match.')).toBeInTheDocument();
    expect(screen.getByText('Conflict')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry failed' })).not.toBeInTheDocument();
    expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1);
  });

  it("shows the server's idempotency-key 409 on a revision row, not the newer-revision text", async () => {
    const detail = 'This idempotency_key was already used for a different upload (another file or other fields).';
    mockedApi.getDocuments.mockResolvedValue([existingDoc()]);
    mockedApi.uploadDocument.mockRejectedValue(httpError(409, detail));
    renderModal();
    addFiles([file('ITEM 10.pdf')]);
    toReview();
    fireEvent.change(await screen.findByRole('textbox', { name: 'Revision note for ITEM 10.pdf' }), {
      target: { value: 'n' },
    });
    await startUpload();
    expect(await screen.findByText(detail)).toBeInTheDocument();
    expect(screen.queryByText('Someone uploaded a newer revision. Refresh and re-match.')).not.toBeInTheDocument();
  });

  it.each([413, 415, 422, 503])('shows the server detail for a %i', async status => {
    mockedApi.uploadDocument.mockRejectedValue(httpError(status, `Server says ${status}`));
    renderModal();
    addFiles([file('ITEM 20.pdf')]);
    toReview();
    await startUpload();
    expect(await screen.findByText(`Server says ${status}`)).toBeInTheDocument();
    expect(screen.getByText('Failed')).toBeInTheDocument();
  });

  it('backs off on a 429 Retry-After and resumes by itself with the same key', async () => {
    mockedApi.uploadDocument
      .mockRejectedValueOnce(httpError(429, 'Too many', { 'retry-after': '0' }))
      .mockResolvedValueOnce(uploaded(8));
    renderModal();
    addFiles([file('ITEM 20.pdf')]);
    toReview();
    await startUpload();
    expect(await screen.findByText('Waiting (rate limited)')).toBeInTheDocument();
    expect(await screen.findByText('Uploaded', {}, { timeout: 3000 })).toBeInTheDocument();
    expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(2);
    expect(sentForm(1).get('idempotency_key')).toBe(sentForm(0).get('idempotency_key'));
  });

  it('Retry failed resends only failed rows, with the same idempotency key and batch id', async () => {
    mockedApi.uploadDocument.mockImplementation(async (form: FormData) => {
      if (form.get('title') === 'ITEM 20') throw httpError(503, 'Unable to save audit record');
      return uploaded(9);
    });
    renderModal();
    addFiles([file('ITEM 20.pdf'), file('WP-1001.dxf')]);
    toReview();
    await startUpload();
    const retry = await screen.findByRole('button', { name: 'Retry failed' });
    const first = mockedApi.uploadDocument.mock.calls.map(call => call[0] as FormData).find(form => form.get('title') === 'ITEM 20')!;
    mockedApi.uploadDocument.mockResolvedValue(uploaded(10));
    await waitFor(() => expect(retry).toBeEnabled());
    fireEvent.click(retry);
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(3));
    const resent = sentForm(2);
    expect(resent.get('title')).toBe('ITEM 20');
    expect(resent.get('idempotency_key')).toBe(first.get('idempotency_key'));
    expect(resent.get('upload_batch_id')).toBe(first.get('upload_batch_id'));
    expect(await screen.findAllByText('Uploaded')).toHaveLength(2);
  });

  it('sends once on a double-click of the confirm button', async () => {
    renderModal();
    addFiles([file('ITEM 20.pdf')]);
    toReview();
    await waitFor(() => expect(uploadButton()).toBeEnabled());
    fireEvent.click(uploadButton());
    const confirm = await screen.findByRole('button', { name: 'Upload' });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    await screen.findByText('Uploaded');
    expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1);
  });

  it('cancel asks to discard, then aborts the in-flight uploads and closes', async () => {
    const pending = deferred<unknown>();
    mockedApi.uploadDocument.mockImplementation(() => pending.promise);
    const { onClose } = renderModal();
    addFiles([file('ITEM 20.pdf')]);
    toReview();
    await startUpload();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    const signal = mockedApi.uploadDocument.mock.calls[0][1] as AbortSignal;
    expect(signal.aborted).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(confirmSpy).toHaveBeenCalled();
    expect(signal.aborted).toBe(true);
    expect(onClose).toHaveBeenCalledWith(false);
  });
});

describe('BOMAttachFilesModal — gaps in the matrix', () => {
  it('blocks Upload on an unmatched row until a line is picked', async () => {
    renderModal();
    addFiles([file('SYSTEM 4.dxf')]);
    toReview();
    expect(uploadButton()).toBeDisabled();
    const picker = screen.getByRole('combobox', { name: 'BOM line for SYSTEM 4.dxf' });
    fireEvent.focus(picker);
    fireEvent.keyDown(picker, { key: 'ArrowDown' });
    fireEvent.click(await screen.findByRole('option', { name: /20 · ACME-100/ }));
    await waitFor(() => expect(uploadButton()).toBeEnabled());
    await startUpload();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    expect(sentForm(0).get('part_id')).toBe('102');
  });

  it('confirms before sending, naming the file, part and revision counts', async () => {
    mockedApi.getDocuments.mockImplementation(async (params?: { part_id?: number }) =>
      params?.part_id === 101 ? [existingDoc()] : []
    );
    renderModal();
    addFiles([file('ITEM 10.pdf'), file('ITEM 20.pdf'), file('ACME-100.dxf')]);
    toReview();
    fireEvent.change(await screen.findByRole('textbox', { name: 'Revision note for ITEM 10.pdf' }), {
      target: { value: 'n' },
    });
    await waitFor(() => expect(uploadButton()).toBeEnabled());
    expect(uploadButton()).toHaveAccessibleName('Upload 3 files to 2 parts');
    fireEvent.click(uploadButton());
    expect(mockedApi.uploadDocument).not.toHaveBeenCalled();
    expect(
      await screen.findByText(
        'Upload 3 files to 2 parts: 1 as new revision of existing documents, 2 as new documents. There is no bulk undo.'
      )
    ).toBeInTheDocument();
    const cancels = screen.getAllByRole('button', { name: 'Cancel' });
    fireEvent.click(cancels[cancels.length - 1]);
    await waitFor(() => expect(screen.queryByText(/There is no bulk undo/)).not.toBeInTheDocument());
    expect(mockedApi.uploadDocument).not.toHaveBeenCalled();
    expect(uploadButton()).toBeEnabled();
  });

  it('registers a beforeunload guard while rows are unsettled and drops it once all are done', async () => {
    const add = jest.spyOn(window, 'addEventListener');
    const remove = jest.spyOn(window, 'removeEventListener');
    try {
      renderModal();
      expect(add.mock.calls.some(([type]) => type === 'beforeunload')).toBe(false);
      addFiles([file('ITEM 20.pdf')]);
      expect(add.mock.calls.some(([type]) => type === 'beforeunload')).toBe(true);
      toReview();
      await startUpload();
      await screen.findByText('Uploaded');
      await waitFor(() => expect(remove.mock.calls.some(([type]) => type === 'beforeunload')).toBe(true));
    } finally {
      add.mockRestore();
      remove.mockRestore();
    }
  });
});

describe('BOMAttachFilesModal — 429 backoff (fake timers)', () => {
  afterEach(() => {
    jest.useRealTimers();
  });

  const reachUpload = async () => {
    renderModal();
    addFiles([file('ITEM 20.pdf')]);
    toReview();
    await waitFor(() => expect(uploadButton()).toBeEnabled());
    jest.useFakeTimers();
    fireEvent.click(uploadButton());
    fireEvent.click(await screen.findByRole('button', { name: 'Upload' }));
  };

  it('waits the Retry-After seconds before resuming, with the same key', async () => {
    mockedApi.uploadDocument
      .mockRejectedValueOnce(httpError(429, 'Too many', { 'retry-after': '3' }))
      .mockResolvedValueOnce(uploaded(8));
    await reachUpload();
    expect(await screen.findByText('Waiting (rate limited)')).toBeInTheDocument();
    expect(screen.getByText('Too many requests; resuming in 3 s.')).toBeInTheDocument();
    await act(async () => {
      jest.advanceTimersByTime(2900);
    });
    expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1);
    await act(async () => {
      jest.advanceTimersByTime(200);
    });
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(2));
    expect(sentForm(1).get('idempotency_key')).toBe(sentForm(0).get('idempotency_key'));
    expect(await screen.findByText('Uploaded')).toBeInTheDocument();
  });

  it('honours an HTTP-date Retry-After and clamps it to 60 s', async () => {
    mockedApi.uploadDocument
      .mockRejectedValueOnce(
        httpError(429, 'Too many', { 'retry-after': new Date(Date.now() + 10 * 60 * 1000).toUTCString() })
      )
      .mockResolvedValueOnce(uploaded(8));
    await reachUpload();
    expect(await screen.findByText('Too many requests; resuming in 60 s.')).toBeInTheDocument();
    await act(async () => {
      jest.advanceTimersByTime(59_000);
    });
    expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1);
    await act(async () => {
      jest.advanceTimersByTime(1_500);
    });
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(2));
  });

  it('falls back to 5 s without a Retry-After header', async () => {
    mockedApi.uploadDocument.mockRejectedValueOnce(httpError(429, 'Too many')).mockResolvedValueOnce(uploaded(8));
    await reachUpload();
    expect(await screen.findByText('Too many requests; resuming in 5 s.')).toBeInTheDocument();
    await act(async () => {
      jest.advanceTimersByTime(4_900);
    });
    expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1);
    await act(async () => {
      jest.advanceTimersByTime(200);
    });
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(2));
  });

  it('stops after 5 automatic resumes and leaves the row for Retry failed, same key', async () => {
    mockedApi.uploadDocument.mockRejectedValue(httpError(429, 'Too many', { 'retry-after': '1' }));
    await reachUpload();
    for (let i = 0; i < 5; i += 1) {
      await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(i + 1));
      await act(async () => {
        jest.advanceTimersByTime(1_000);
      });
    }
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(6));
    expect(await screen.findByText('Still rate limited. Use Retry failed to send it again.')).toBeInTheDocument();
    await act(async () => {
      jest.advanceTimersByTime(120_000);
    });
    expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(6);

    mockedApi.uploadDocument.mockResolvedValue(uploaded(9));
    const retry = screen.getByRole('button', { name: 'Retry failed' });
    await waitFor(() => expect(retry).toBeEnabled());
    fireEvent.click(retry);
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(7));
    const keys = mockedApi.uploadDocument.mock.calls.map(call => (call[0] as FormData).get('idempotency_key'));
    expect(new Set(keys).size).toBe(1);
    expect(await screen.findByText('Uploaded')).toBeInTheDocument();
  });

  it('cancel during a backoff aborts it and sends nothing more', async () => {
    mockedApi.uploadDocument.mockRejectedValueOnce(httpError(429, 'Too many', { 'retry-after': '30' }));
    await reachUpload();
    await screen.findByText('Waiting (rate limited)');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await act(async () => {
      jest.advanceTimersByTime(60_000);
    });
    expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1);
  });
});

describe('BOMAttachFilesModal — unsaved changes', () => {
  it('asks before discarding added files and stays open when refused', () => {
    confirmSpy.mockReturnValue(false);
    const { onClose } = renderModal();
    addFiles([file('ITEM 20.pdf')]);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(confirmSpy).toHaveBeenCalledWith('You have unsaved changes. Discard them?');
    expect(onClose).not.toHaveBeenCalled();
  });

  it('closes without asking when nothing was added, and reports uploads on close', async () => {
    const { onClose, unmount } = renderModal();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(confirmSpy).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledWith(false);
    unmount();

    const second = renderModal();
    addFiles([file('ITEM 20.pdf')]);
    toReview();
    await startUpload();
    await screen.findByText('Uploaded');
    confirmSpy.mockClear();
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(confirmSpy).not.toHaveBeenCalled();
    expect(second.onClose).toHaveBeenCalledWith(true);
  });
});

describe('BOMAttachFilesModal — React.StrictMode', () => {
  it('still checks existing documents and uploads under the dev double mount', async () => {
    const onClose = jest.fn();
    render(
      <React.StrictMode>
        <BOMAttachFilesModal bom={makeBom()} onClose={onClose} />
      </React.StrictMode>
    );
    addFiles([file('ITEM 20.pdf')]);
    toReview();
    // Would stay "Checking existing documents…" forever with an already-aborted controller.
    await waitFor(() => expect(uploadButton()).toBeEnabled());
    expect(screen.queryByText(/Checking existing documents/)).not.toBeInTheDocument();
    await startUpload();
    await waitFor(() => expect(mockedApi.uploadDocument).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('Uploaded')).toBeInTheDocument();
  });
});
