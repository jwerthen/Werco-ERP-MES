/**
 * Upload Document — the one upload form, shared by the Documents page and a part's Documents tab.
 *
 * Extracted from `pages/Documents.tsx` with its behavior unchanged: the form keeps its values
 * across close / reopen (it stays mounted; only a successful upload resets it), the part is
 * required only for a part-bound type, and a server-raised access level is announced as a
 * `warning` toast rather than a plain success, because the uploader may no longer be able to
 * see the document they just saved.
 *
 * `lockedPartId` pins the upload to one part (the Part Detail Documents tab): the part picker is
 * shown disabled with that part, and the id is always sent. Visibility, the access-level raise
 * and every refusal stay the server's (`POST /documents/upload`).
 */

import React, { useEffect, useMemo, useState } from 'react';
import api from '../../services/api';
import { Modal } from '../ui/Modal';
import { FormField } from '../ui/FormField';
import { useToast } from '../ui';
import {
  DOCUMENT_ACCESS_DESCRIPTIONS,
  DOCUMENT_ACCESS_LABELS,
  DOCUMENT_ACCESS_LEVELS,
  isDocumentAccessLevel,
  accessLevelRaisedNotice,
  serverRaisedAccessLevel,
  type DocumentAccessLevel,
  type DocumentUploadResult,
} from '../../types/documentAccess';
import { DOCUMENT_UPLOAD_ACCEPT, documentUploadProblem } from '../../utils/documentUploadPolicy';

export interface DocumentUploadPartChoice {
  id: number;
  part_number: string;
  name: string;
}

export interface DocumentUploadTypeChoice {
  value: string;
  label: string;
}

/**
 * Document types that describe one part, and so must name it on upload: a drawing, an
 * inspection plan and an FAI report are found by part number. Every other type (procedures,
 * work instructions, specifications, forms and quality records) can be company-wide, so the
 * part is optional there. The API has always accepted a part-less upload; this is a UI rule.
 * The choice (a part, or none) stays on every later revision: a revision must keep its
 * predecessor's part link. So never pick a placeholder part to get past the form.
 *
 * Each entry is the noun phrase the form uses for that type, written out rather than derived
 * from the API's label ("Fai" would read "a fai").
 */
const PART_REQUIRED_TYPE_PHRASES: Readonly<Record<string, { a: string; this: string }>> = {
  drawing: { a: 'a drawing', this: 'this drawing' },
  inspection_plan: { a: 'an inspection plan', this: 'this inspection plan' },
  fai: { a: 'an FAI report', this: 'this FAI report' },
};
export const PART_REQUIRED_DOCUMENT_TYPES: ReadonlySet<string> = new Set(Object.keys(PART_REQUIRED_TYPE_PHRASES));

interface UploadFormState {
  title: string;
  document_type: string;
  description: string;
  part_id: number;
  revision: string;
  access_level: DocumentAccessLevel;
  file: File | null;
}

const blankForm = (partId: number): UploadFormState => ({
  title: '',
  document_type: 'drawing',
  description: '',
  part_id: partId,
  revision: 'A',
  access_level: 'standard',
  file: null,
});

interface DocumentUploadModalProps {
  open: boolean;
  onClose: () => void;
  /** Part choices for the picker. With `lockedPartId`, pass at least that part (for its label). */
  parts: DocumentUploadPartChoice[];
  documentTypes: DocumentUploadTypeChoice[];
  /** Pin the upload to this part: the picker is disabled and the id is always sent. */
  lockedPartId?: number;
  /**
   * Called after a successful upload, once the form has reset and the toast is shown, with the
   * SERVER's saved document (so a caller can preselect it; the record-change dialog does).
   */
  onUploaded: (saved: DocumentUploadResult) => void;
  /** Told when an upload starts and ends, so a host form can refuse to submit in between. */
  onBusyChange?: (busy: boolean) => void;
}

export function DocumentUploadModal({
  open,
  onClose,
  parts,
  documentTypes,
  lockedPartId,
  onUploaded,
  onBusyChange,
}: DocumentUploadModalProps) {
  const { showToast } = useToast();
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [uploadForm, setUploadForm] = useState<UploadFormState>(() => blankForm(lockedPartId ?? 0));
  const partsById = useMemo(() => new Map(parts.map(part => [part.id, part])), [parts]);
  const locked = lockedPartId !== undefined && lockedPartId > 0;
  const partRequiredPhrase = PART_REQUIRED_TYPE_PHRASES[uploadForm.document_type];
  const partRequired = partRequiredPhrase !== undefined;

  // A locked part follows the page (Part Detail can move to another part without remounting).
  useEffect(() => {
    if (locked) setUploadForm(form => (form.part_id === lockedPartId ? form : { ...form, part_id: lockedPartId }));
  }, [locked, lockedPartId]);

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!uploadForm.file) {
      showToast('error', 'Please select a file');
      return;
    }
    // Refuse what the server would refuse (415 / 413) before sending up to 50 MB for nothing.
    const fileProblem = documentUploadProblem(uploadForm.file);
    if (fileProblem) {
      setActionError(fileProblem);
      return;
    }
    if (!locked && partRequiredPhrase && !partsById.has(uploadForm.part_id)) {
      setActionError(
        `Select the associated part before uploading ${partRequiredPhrase.this} so it can be found by part number.`
      );
      return;
    }

    const formData = new FormData();
    formData.append('file', uploadForm.file);
    formData.append('title', uploadForm.title);
    formData.append('document_type', uploadForm.document_type);
    formData.append('description', uploadForm.description);
    formData.append('revision', uploadForm.revision);
    formData.append('access_level', uploadForm.access_level);
    if (locked) {
      // The tab's part, always: the picker cannot change it.
      formData.append('part_id', String(lockedPartId));
    } else if (partsById.has(uploadForm.part_id)) {
      // Only a part from the loaded list is ever sent; "no part" sends nothing (company-wide).
      formData.append('part_id', uploadForm.part_id.toString());
    }

    if (actionBusy) return;
    setActionBusy(true);
    onBusyChange?.(true);
    setActionError('');
    try {
      const saved = (await api.uploadDocument(formData)) as DocumentUploadResult;
      const requested = uploadForm.access_level;
      onClose();
      setUploadForm(blankForm(locked ? lockedPartId : 0));
      if (saved && serverRaisedAccessLevel(requested, saved)) {
        // The upload succeeded, but not at the level asked for: say so until dismissed.
        showToast('warning', accessLevelRaisedNotice('Document uploaded', requested, saved));
      } else {
        showToast('success', 'Document uploaded');
      }
      onUploaded(saved);
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setActionError(
        typeof detail === 'string'
          ? detail
          : Array.isArray(detail)
            ? detail.map((item: any) => item.msg).join('; ')
            : 'Unable to save. Check your entries and try again.'
      );
      showToast('error', err.response?.data?.detail || 'Failed to upload document');
    } finally {
      setActionBusy(false);
      onBusyChange?.(false);
    }
  };

  const lockedPart = locked ? partsById.get(lockedPartId) : undefined;

  return (
    <Modal open={open} onClose={onClose} size="md" closeOnBackdrop={false}>
      {actionError && (
        <p role="alert" className="text-red-300 p-3">
          {actionError}
        </p>
      )}
      {actionBusy && (
        <p role="status" className="text-slate-400 p-3">
          Saving…
        </p>
      )}
      <h3 className="text-lg font-semibold mb-4">Upload Document</h3>
      <form onSubmit={handleUpload} className="space-y-4">
        <FormField label="File" required>
          {field => (
            <input
              {...field}
              type="file"
              accept={DOCUMENT_UPLOAD_ACCEPT}
              onChange={e => setUploadForm({ ...uploadForm, file: e.target.files?.[0] || null })}
              className="input"
              required
            />
          )}
        </FormField>
        <FormField label="Title" required>
          {field => (
            <input
              {...field}
              type="text"
              value={uploadForm.title}
              onChange={e => setUploadForm({ ...uploadForm, title: e.target.value })}
              className="input"
              placeholder="Document title"
              required
            />
          )}
        </FormField>
        <div className="grid grid-cols-2 gap-4">
          <FormField label="Type">
            {field => (
              <select
                {...field}
                value={uploadForm.document_type}
                onChange={e => setUploadForm({ ...uploadForm, document_type: e.target.value })}
                className="input"
              >
                {documentTypes.map(t => (
                  <option key={t.value} value={t.value}>
                    {t.label}
                  </option>
                ))}
              </select>
            )}
          </FormField>
          <FormField label="Revision">
            {field => (
              <input
                {...field}
                type="text"
                value={uploadForm.revision}
                onChange={e => setUploadForm({ ...uploadForm, revision: e.target.value })}
                className="input"
              />
            )}
          </FormField>
        </div>
        {locked ? (
          <FormField label="Associated Part" help="Uploaded to this part. Every later revision keeps the part link.">
            {field => (
              <select {...field} value={lockedPartId} disabled className="input">
                <option value={lockedPartId}>
                  {lockedPart ? `${lockedPart.part_number} - ${lockedPart.name}` : `Part #${lockedPartId}`}
                </option>
              </select>
            )}
          </FormField>
        ) : (
          <FormField
            label="Associated Part"
            required={partRequired}
            help={
              partRequiredPhrase
                ? `Required for ${partRequiredPhrase.a}, so it can be found by part number. Choose the part explicitly; filenames are not used to infer a link.`
                : 'Optional. Leave it blank for a company-wide document such as a procedure or form. Every later revision keeps this choice, a part or no part.'
            }
          >
            {field => (
              <select
                {...field}
                value={uploadForm.part_id || ''}
                onChange={e => setUploadForm({ ...uploadForm, part_id: Number(e.target.value) })}
                className="input"
                required={partRequired}
              >
                <option value="">
                  {partRequired ? 'Select the associated part' : 'No part (company-wide document)'}
                </option>
                {parts.map(p => (
                  <option key={p.id} value={p.id}>
                    {p.part_number} - {p.name}
                  </option>
                ))}
              </select>
            )}
          </FormField>
        )}
        <FormField
          label="Access level"
          help={`${DOCUMENT_ACCESS_DESCRIPTIONS[uploadForm.access_level]} If the part's customer is export-controlled, the server saves it as ${DOCUMENT_ACCESS_LABELS.export_controlled} whatever is chosen here.`}
        >
          {field => (
            <select
              {...field}
              value={uploadForm.access_level}
              onChange={e => {
                const next = e.target.value;
                if (isDocumentAccessLevel(next)) setUploadForm({ ...uploadForm, access_level: next });
              }}
              className="input"
            >
              {DOCUMENT_ACCESS_LEVELS.map(level => (
                <option key={level} value={level}>
                  {DOCUMENT_ACCESS_LABELS[level]}
                </option>
              ))}
            </select>
          )}
        </FormField>
        <FormField label="Description">
          {field => (
            <textarea
              {...field}
              value={uploadForm.description}
              onChange={e => setUploadForm({ ...uploadForm, description: e.target.value })}
              className="input"
              rows={2}
            />
          )}
        </FormField>
        <div className="flex justify-end gap-3 pt-4 border-t">
          <button type="button" onClick={onClose} className="btn-secondary">
            Cancel
          </button>
          <button disabled={actionBusy} type="submit" className="btn-primary">
            Upload
          </button>
        </div>
      </form>
    </Modal>
  );
}

export default DocumentUploadModal;
