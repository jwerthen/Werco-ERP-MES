/**
 * Part Detail → BOM → "Attach files to BOM": drop a folder's worth of drawings / CAD files, match
 * each to a DIRECT line of this BOM, confirm, and upload each onto that line's COMPONENT part.
 *
 * Three steps: Add files → Review matches → Upload results.
 *
 * The worst failure is a drawing on the wrong part, so:
 * - matching is `utils/bomFileMatch` (exact rules, no fuzzy matching); every ambiguous or
 *   unmatched row needs an explicit pick before Upload is enabled;
 * - the component and any predecessor document are FROZEN into the row at review time, and a
 *   BOM reload while reviewing invalidates and re-matches every row;
 * - Upload goes through a ConfirmDialog naming the file and part counts.
 *
 * Upload: a pool of 2 (the server's document-number lock serializes uploads anyway, and the
 * shop shares one rate-limit IP), one AbortController, one `upload_batch_id` for the batch,
 * and a per-row `idempotency_key` generated ONCE when the row is created and reused on every
 * retry, so a retry after a lost response can never create a second document. Done comes only
 * from a 2xx. A 409 (someone uploaded a newer revision) is terminal and never retried; a 429
 * backs off on `Retry-After` and resumes by itself.
 *
 * A server-raised access level still reads "Uploaded", with no mention (owner decision).
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowUpTrayIcon, XMarkIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { BOM, BOMItem } from '../../types/engineering';
import { documentAccessLevel, type DocumentAccessLevel, type DocumentUploadResult } from '../../types/documentAccess';
import { Modal } from '../ui/Modal';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { ComboBox, type ComboBoxOption } from '../ui/ComboBox';
import { Button } from '../ui/Button';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { BomFileMatch, BomFileMatchLine, fileStem, matchFileToBomLine } from '../../utils/bomFileMatch';
import { nextRevisionLabelOrBlank } from '../../utils/revisionLabel';
import { DOCUMENT_UPLOAD_ACCEPT, documentFileExtension, documentUploadProblem } from '../../utils/documentUploadPolicy';
import { apiErrorDetail, apiErrorStatus } from '../../utils/apiError';

export const BOM_ATTACH_MAX_FILES = 50;
export const BOM_ATTACH_UPLOAD_CONCURRENCY = 2;
export const BOM_ATTACH_DOC_CHECK_CONCURRENCY = 3;
/** Same page size as the Documents tab (`PART_DOCUMENTS_LIMIT`). */
const DOC_CHECK_LIMIT = 200;
/** Automatic 429 resumes per row before it waits for "Retry failed". */
const MAX_RATE_LIMIT_RESUMES = 5;
const DEFAULT_RETRY_AFTER_MS = 5000;
const MIN_RETRY_AFTER_MS = 250;
const MAX_RETRY_AFTER_MS = 60000;

export const NEWER_REVISION_MESSAGE = 'Someone uploaded a newer revision. Refresh and re-match.';

const CAD_EXTENSIONS = new Set(['.dxf', '.dwg', '.step', '.stp', '.igs', '.iges']);

/** Owner default: PDF → drawing, DXF / DWG / STEP / IGES → cad, anything else → other. */
export function documentTypeForFile(fileName: string): string {
  const extension = documentFileExtension(fileName);
  if (extension === '.pdf') return 'drawing';
  if (extension && CAD_EXTENSIONS.has(extension)) return 'cad';
  return 'other';
}

/** A UUID v4 (the server refuses any other shape with 422). */
export function newUploadKey(): string {
  const native = globalThis.crypto?.randomUUID?.();
  if (native) return native;
  const bytes = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes);
  else for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** The fields of a `GET /documents` row a revision upload copies. */
interface ExistingDocument {
  id: number;
  document_number: string;
  revision: string;
  title: string;
  document_type: string;
  description?: string | null;
  file_name?: string | null;
  part_id?: number | null;
  work_order_id?: number | null;
  vendor_id?: number | null;
  access_level?: DocumentAccessLevel;
}

type RowStatus = 'queued' | 'uploading' | 'done' | 'error' | 'conflict' | 'rate_limited';
type DocCheck = 'loading' | 'error' | ExistingDocument[];
type Step = 'add' | 'review' | 'upload';

interface AttachRow {
  key: string;
  file: File;
  /** Why the server would refuse this file; such a row is listed and never uploaded. */
  problem: string | null;
  /** Generated once, here, and sent on every attempt. */
  idempotencyKey: string;
  match: BomFileMatch;
  lineId: number | null;
  /** Frozen with the line pick. */
  componentId: number | null;
  componentRevision: string;
  /** Existing documents this file matches, frozen when the component's check answers. null = not yet. */
  hits: ExistingDocument[] | null;
  /** 'new', `rev:<document id>`, or '' (several documents match: the user must choose). */
  choice: string;
  revision: string;
  /** Per-row revision note; blank uses the shared note. */
  note: string;
  title: string;
  documentType: string;
  status: RowStatus;
  message?: string;
  result?: DocumentUploadResult;
}

const fileKey = (file: File) => `${file.name}\u0000${file.size}`;

function bomLines(items: readonly BOMItem[]): BomFileMatchLine[] {
  return items.map(item => ({
    id: item.id,
    find_number: item.find_number ?? null,
    splice_group: item.splice_group ?? null,
    component: {
      id: item.component_part_id,
      part_number: item.component_part?.part_number ?? null,
      drawing_number: item.component_part?.drawing_number ?? null,
    },
  }));
}

/** Point a row at a line (or none), clearing everything decided for the previous one. */
function withLine(row: AttachRow, item: BOMItem | undefined): AttachRow {
  return {
    ...row,
    lineId: item ? item.id : null,
    componentId: item ? item.component_part_id : null,
    componentRevision: item?.component_part?.revision?.trim() || 'A',
    hits: null,
    choice: '',
    revision: '',
  };
}

function rematch(row: AttachRow, items: readonly BOMItem[], lines: BomFileMatchLine[]): AttachRow {
  const match = matchFileToBomLine(row.file.name, lines);
  const item = match.status === 'matched' ? items.find(candidate => candidate.id === match.lineId) : undefined;
  return withLine({ ...row, match }, item);
}

/** Apply the component's existing documents: a same-named one defaults to its next revision. */
function withExisting(row: AttachRow, documents: ExistingDocument[]): AttachRow {
  const stem = fileStem(row.file.name).trim().toLowerCase();
  const name = row.file.name.toLowerCase();
  const hits = documents.filter(
    doc => (doc.title ?? '').trim().toLowerCase() === stem || (doc.file_name ?? '').toLowerCase() === name
  );
  if (hits.length === 1) {
    return { ...row, hits, choice: `rev:${hits[0].id}`, revision: nextRevisionLabelOrBlank(hits[0].revision) };
  }
  // Several documents share the name: never pick one.
  if (hits.length > 1) return { ...row, hits, choice: '', revision: '' };
  return { ...row, hits, choice: 'new', revision: row.componentRevision };
}

function predecessorOf(row: AttachRow): ExistingDocument | undefined {
  if (!row.choice.startsWith('rev:')) return undefined;
  const id = Number(row.choice.slice(4));
  return row.hits?.find(doc => doc.id === id);
}

function retryAfterMs(err: unknown): number {
  const headers = (err as { response?: { headers?: Record<string, unknown> } } | null)?.response?.headers;
  const raw = headers?.['retry-after'] ?? headers?.['Retry-After'];
  let ms = DEFAULT_RETRY_AFTER_MS;
  if (typeof raw === 'string' || typeof raw === 'number') {
    const seconds = Number(raw);
    if (Number.isFinite(seconds)) ms = seconds * 1000;
    else {
      const at = Date.parse(String(raw));
      if (Number.isFinite(at)) ms = at - Date.now();
    }
  }
  return Math.min(MAX_RETRY_AFTER_MS, Math.max(MIN_RETRY_AFTER_MS, ms));
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise(resolve => {
    if (signal.aborted) return resolve();
    const timer = setTimeout(done, ms);
    function done() {
      clearTimeout(timer);
      signal.removeEventListener('abort', done);
      resolve();
    }
    signal.addEventListener('abort', done);
  });
}

const STATUS_TEXT: Record<RowStatus, string> = {
  queued: 'Queued',
  uploading: 'Uploading…',
  done: 'Uploaded',
  error: 'Failed',
  conflict: 'Conflict',
  rate_limited: 'Waiting (rate limited)',
};

const STATUS_CLASS: Record<RowStatus, string> = {
  queued: 'text-slate-400',
  uploading: 'text-blue-300',
  done: 'text-green-400',
  error: 'text-red-300',
  conflict: 'text-amber-300',
  rate_limited: 'text-amber-300',
};

const FALLBACK_TYPES = [
  { value: 'drawing', label: 'Drawing' },
  { value: 'cad', label: 'CAD' },
  { value: 'other', label: 'Other' },
];

export interface BOMAttachFilesModalProps {
  bom: BOM;
  /** `uploaded` is true when at least one file was saved. */
  onClose: (uploaded: boolean) => void;
}

export function BOMAttachFilesModal({ bom, onClose }: BOMAttachFilesModalProps) {
  const [step, setStep] = useState<Step>('add');
  const [rows, setRows] = useState<AttachRow[]>([]);
  const [addError, setAddError] = useState('');
  const [notice, setNotice] = useState('');
  const [dragActive, setDragActive] = useState(false);
  const [sharedNote, setSharedNote] = useState('');
  const [docChecks, setDocChecks] = useState<Record<number, DocCheck>>({});
  const [documentTypes, setDocumentTypes] = useState(FALLBACK_TYPES);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [running, setRunning] = useState(false);

  const rowsRef = useRef(rows);
  rowsRef.current = rows;
  const sharedNoteRef = useRef(sharedNote);
  sharedNoteRef.current = sharedNote;
  const docChecksRef = useRef(docChecks);
  docChecksRef.current = docChecks;
  // Replaced by the mount effect below; the initial value only covers the first render.
  const abortRef = useRef(new AbortController());
  // Guards both start verbs synchronously (state from a render closure can lag a fast double click).
  const runningRef = useRef(false);
  const batchIdRef = useRef(newUploadKey());
  const startedRef = useRef(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const items = bom.items;
  const lines = useMemo(() => bomLines(items), [items]);
  const itemById = useMemo(() => new Map(items.map(item => [item.id, item])), [items]);

  const uploadable = rows.filter(row => row.problem === null);
  const allSettled =
    step === 'upload' && uploadable.every(row => row.status === 'done' || row.status === 'conflict');
  const { confirmDiscard } = useUnsavedChanges(uploadable.length > 0 && !allSettled);

  const updateRow = useCallback((key: string, patch: Partial<AttachRow> | ((row: AttachRow) => AttachRow)) => {
    setRows(current =>
      current.map(row => (row.key === key ? (typeof patch === 'function' ? patch(row) : { ...row, ...patch }) : row))
    );
  }, []);

  // Abort anything still in flight when the modal goes away (route change included). The controller
  // is created INSIDE the effect: StrictMode's mount → cleanup → mount would otherwise leave the ref
  // holding the controller the first cleanup already aborted, and every request would die at once.
  useEffect(() => {
    const controller = new AbortController();
    abortRef.current = controller;
    return () => controller.abort();
  }, []);

  useEffect(() => {
    let active = true;
    api
      .getDocumentTypes()
      .then((types: unknown) => {
        if (active && Array.isArray(types) && types.length > 0) setDocumentTypes(types as typeof FALLBACK_TYPES);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  // A BOM reload while reviewing invalidates every frozen pick: match again from scratch.
  const itemsRef = useRef(items);
  useEffect(() => {
    if (itemsRef.current === items) return;
    itemsRef.current = items;
    if (step === 'upload' || rowsRef.current.length === 0) return;
    // Existing-document lists are re-read too, so the re-match really starts from scratch.
    setDocChecks({});
    setRows(current => current.map(row => (row.problem ? row : rematch(row, items, lines))));
    setNotice('The BOM changed while this was open, so every file was matched again. Check the matches.');
  }, [items, lines, step]);

  // Existing-document check: one latest-only read per distinct component, three at a time.
  const checkQueueRef = useRef<number[]>([]);
  const checkActiveRef = useRef(0);
  const pumpChecks = useCallback(() => {
    while (checkActiveRef.current < BOM_ATTACH_DOC_CHECK_CONCURRENCY && checkQueueRef.current.length > 0) {
      const partId = checkQueueRef.current.shift() as number;
      checkActiveRef.current += 1;
      const signal = abortRef.current.signal;
      api
        .getDocuments({ part_id: partId, latest_only: true, limit: DOC_CHECK_LIMIT }, signal)
        .then((documents: unknown) => {
          const list = (Array.isArray(documents) ? documents : []) as ExistingDocument[];
          if (signal.aborted) return;
          setDocChecks(current => ({ ...current, [partId]: list }));
          setRows(current =>
            current.map(row => (row.componentId === partId && row.hits === null ? withExisting(row, list) : row))
          );
        })
        .catch(() => {
          if (!signal.aborted) setDocChecks(current => ({ ...current, [partId]: 'error' }));
        })
        .finally(() => {
          checkActiveRef.current -= 1;
          pumpChecks();
        });
    }
  }, []);

  useEffect(() => {
    if (step !== 'review') return;
    const wanted = new Set<number>();
    rows.forEach(row => {
      if (row.problem === null && row.componentId !== null && docChecks[row.componentId] === undefined) {
        wanted.add(row.componentId);
      }
    });
    if (wanted.size === 0) return;
    setDocChecks(current => {
      const next = { ...current };
      wanted.forEach(id => {
        next[id] = 'loading';
      });
      return next;
    });
    checkQueueRef.current.push(...Array.from(wanted));
    pumpChecks();
  }, [rows, docChecks, step, pumpChecks]);

  // A row whose component was already checked takes its defaults at once.
  useEffect(() => {
    if (rows.some(row => row.componentId !== null && row.hits === null && Array.isArray(docChecks[row.componentId]))) {
      setRows(current =>
        current.map(row => {
          const check = row.componentId !== null ? docChecks[row.componentId] : undefined;
          return row.hits === null && Array.isArray(check) ? withExisting(row, check) : row;
        })
      );
    }
  }, [rows, docChecks]);

  // ── Add files ────────────────────────────────────────────────────────────

  const addFiles = (incoming: File[]) => {
    setAddError('');
    const seen = new Set(rowsRef.current.map(row => fileKey(row.file)));
    const fresh: File[] = [];
    incoming.forEach(file => {
      const key = fileKey(file);
      if (seen.has(key)) return;
      seen.add(key);
      fresh.push(file);
    });
    if (rowsRef.current.length + fresh.length > BOM_ATTACH_MAX_FILES) {
      setAddError(
        `At most ${BOM_ATTACH_MAX_FILES} files per batch. None of these ${fresh.length} were added; ` +
          'attach the rest in another batch.'
      );
      return;
    }
    const built = fresh.map(file => {
      const sizeProblem = file.size === 0 ? 'This file is empty.' : null;
      const base: AttachRow = {
        key: newUploadKey(),
        file,
        problem: sizeProblem ?? documentUploadProblem(file),
        idempotencyKey: newUploadKey(),
        match: { status: 'unmatched', rule: null, candidates: [], reason: '' },
        lineId: null,
        componentId: null,
        componentRevision: 'A',
        hits: null,
        choice: '',
        revision: '',
        note: '',
        title: fileStem(file.name),
        documentType: documentTypeForFile(file.name),
        status: 'queued',
      };
      return rematch(base, items, lines);
    });
    setRows(current => [...current, ...built]);
  };

  const handleDrag = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.type === 'dragenter' || e.type === 'dragover') setDragActive(true);
    else if (e.type === 'dragleave') setDragActive(false);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setDragActive(false);
    if (e.dataTransfer?.files?.length) addFiles(Array.from(e.dataTransfer.files));
  };

  const removeRow = (key: string) => setRows(current => current.filter(row => row.key !== key));

  // ── Review ───────────────────────────────────────────────────────────────

  const pickLine = (key: string, value: string) => {
    const item = value ? itemById.get(Number(value)) : undefined;
    updateRow(key, row => {
      const next = withLine(row, item);
      const check = next.componentId !== null ? docChecksRef.current[next.componentId] : undefined;
      return Array.isArray(check) ? withExisting(next, check) : next;
    });
  };

  const pickChoice = (key: string, choice: string) => {
    updateRow(key, row => {
      const next = { ...row, choice };
      const predecessor = predecessorOf(next);
      if (predecessor) return { ...next, revision: nextRevisionLabelOrBlank(predecessor.revision) };
      if (choice === 'new') return { ...next, revision: row.componentRevision };
      return { ...next, revision: '' };
    });
  };

  const effectiveNote = (row: AttachRow) => row.note.trim() || sharedNote.trim();

  const rowBlocker = (row: AttachRow): string | null => {
    if (row.problem) return null;
    if (row.lineId === null || row.componentId === null) return 'Choose the BOM line.';
    const check = docChecks[row.componentId];
    if (check === 'error') return "Couldn't check this part's documents.";
    if (!Array.isArray(check) || row.hits === null) return 'Checking existing documents…';
    if (!row.choice) return 'Choose a new document or the document to revise.';
    if (!row.revision.trim()) return 'Enter a revision.';
    if (row.choice === 'new' && !row.title.trim()) return 'Enter a title.';
    if (row.choice !== 'new' && !effectiveNote(row)) return 'Enter a revision note.';
    return null;
  };

  const blockers = uploadable.map(rowBlocker).filter((blocker): blocker is string => blocker !== null);
  const partCount = new Set(uploadable.map(row => row.componentId)).size;
  const revisionCount = uploadable.filter(row => row.choice.startsWith('rev:')).length;
  const canUpload = step === 'review' && uploadable.length > 0 && blockers.length === 0;
  const checkFailed = Object.values(docChecks).some(check => check === 'error');

  const retryChecks = () => {
    setDocChecks(current => {
      const next: Record<number, DocCheck> = {};
      Object.entries(current).forEach(([id, check]) => {
        if (check !== 'error') next[Number(id)] = check;
      });
      return next;
    });
  };

  const lineOptions = (row: AttachRow): ComboBoxOption[] => {
    const describe = (item: BOMItem): ComboBoxOption => ({
      value: String(item.id),
      label: `${item.find_number || item.item_number} · ${item.component_part?.part_number ?? `Part #${item.component_part_id}`}`,
      hint: item.component_part?.name,
    });
    const candidates = new Set(row.match.candidates);
    if (row.match.status !== 'ambiguous' || candidates.size === 0) return items.map(describe);
    return [
      ...items.filter(item => candidates.has(item.id)).map(item => ({ ...describe(item), group: 'Candidates' })),
      ...items.filter(item => !candidates.has(item.id)).map(item => ({ ...describe(item), group: 'Other lines' })),
    ];
  };

  // ── Upload ───────────────────────────────────────────────────────────────

  const buildForm = (row: AttachRow): FormData => {
    const data = new FormData();
    data.append('file', row.file);
    const predecessor = predecessorOf(row);
    if (predecessor) {
      // A revision must keep its predecessor's type and links (else 422) and its title.
      data.append('title', predecessor.title);
      data.append('document_type', predecessor.document_type);
      data.append('description', predecessor.description || '');
      data.append('previous_revision_id', String(predecessor.id));
      data.append('revision_notes', row.note.trim() || sharedNoteRef.current.trim());
      data.append('access_level', documentAccessLevel(predecessor));
      if (predecessor.part_id) data.append('part_id', String(predecessor.part_id));
      if (predecessor.work_order_id) data.append('work_order_id', String(predecessor.work_order_id));
      if (predecessor.vendor_id) data.append('vendor_id', String(predecessor.vendor_id));
    } else {
      data.append('title', row.title.trim());
      data.append('document_type', row.documentType);
      data.append('part_id', String(row.componentId));
    }
    data.append('revision', row.revision.trim());
    data.append('idempotency_key', row.idempotencyKey);
    data.append('upload_batch_id', batchIdRef.current);
    return data;
  };

  const uploadOne = async (key: string, signal: AbortSignal) => {
    const row = rowsRef.current.find(candidate => candidate.key === key);
    if (!row) return;
    const form = buildForm(row);
    for (let resumes = 0; ; resumes += 1) {
      if (signal.aborted) return;
      updateRow(key, { status: 'uploading', message: undefined });
      try {
        const result = (await api.uploadDocument(form, signal)) as DocumentUploadResult;
        updateRow(key, { status: 'done', result, message: undefined });
        return;
      } catch (err) {
        if (signal.aborted) {
          updateRow(key, { status: 'error', message: 'Cancelled.' });
          return;
        }
        const status = apiErrorStatus(err);
        if (status === 409) {
          // A revision row's 409 is the newer-revision refusal, unless the server says it is about
          // the idempotency key (reused for another upload, or its document deleted): show that.
          const detail = apiErrorDetail(err, '');
          const message =
            predecessorOf(row) && !detail.includes('idempotency_key') ? NEWER_REVISION_MESSAGE : detail || NEWER_REVISION_MESSAGE;
          updateRow(key, { status: 'conflict', message });
          return;
        }
        if (status === 429) {
          if (resumes >= MAX_RATE_LIMIT_RESUMES) {
            updateRow(key, { status: 'rate_limited', message: 'Still rate limited. Use Retry failed to send it again.' });
            return;
          }
          const wait = retryAfterMs(err);
          updateRow(key, {
            status: 'rate_limited',
            message: `Too many requests; resuming in ${Math.ceil(wait / 1000)} s.`,
          });
          await sleep(wait, signal);
          continue;
        }
        updateRow(key, { status: 'error', message: apiErrorDetail(err, 'Upload failed. Retry to send it again.') });
        return;
      }
    }
  };

  const runPool = async (keys: string[]) => {
    const signal = abortRef.current.signal;
    const queue = [...keys];
    runningRef.current = true;
    setRunning(true);
    const worker = async () => {
      for (;;) {
        if (signal.aborted) return;
        const next = queue.shift();
        if (!next) return;
        await uploadOne(next, signal);
      }
    };
    try {
      await Promise.all(
        Array.from({ length: Math.min(BOM_ATTACH_UPLOAD_CONCURRENCY, queue.length) }, () => worker())
      );
    } finally {
      runningRef.current = false;
      if (!signal.aborted) setRunning(false);
    }
  };

  const startUpload = () => {
    if (startedRef.current || !canUpload) return;
    startedRef.current = true;
    setConfirmOpen(false);
    setStep('upload');
    const keys = uploadable.map(row => row.key);
    setRows(current => current.map(row => (row.problem ? row : { ...row, status: 'queued' as const })));
    void runPool(keys);
  };

  const retryFailed = () => {
    if (runningRef.current) return;
    const keys = rowsRef.current
      .filter(row => row.problem === null && (row.status === 'error' || row.status === 'rate_limited'))
      .map(row => row.key);
    if (keys.length === 0) return;
    setRows(current =>
      current.map(row => (keys.includes(row.key) ? { ...row, status: 'queued' as const, message: undefined } : row))
    );
    void runPool(keys);
  };

  const anyDone = rows.some(row => row.status === 'done');
  const requestClose = () => {
    if (!confirmDiscard()) return;
    abortRef.current.abort();
    onClose(anyDone);
  };

  const counts = {
    done: uploadable.filter(row => row.status === 'done').length,
    failed: uploadable.filter(row => row.status === 'error' || row.status === 'rate_limited').length,
    conflict: uploadable.filter(row => row.status === 'conflict').length,
  };

  const stepLabel = step === 'add' ? 'Add files' : step === 'review' ? 'Review matches' : 'Upload results';

  return (
    <Modal open onClose={requestClose} size="6xl" closeOnBackdrop={false} ariaLabel="Attach files to BOM">
      <div className="space-y-4">
        <div className="flex items-start justify-between gap-3 border-b border-slate-700 pb-3">
          <div>
            <h3 className="text-lg font-semibold">Attach files to BOM</h3>
            <p className="text-xs text-slate-400">
              Step {step === 'add' ? 1 : step === 'review' ? 2 : 3} of 3 · {stepLabel} · Files go onto each line's
              component part, matched against this BOM's direct lines only.
            </p>
          </div>
          <button
            type="button"
            onClick={requestClose}
            aria-label="Close attach files"
            title="Close"
            className="text-slate-400 hover:text-white"
          >
            <XMarkIcon className="h-5 w-5" />
          </button>
        </div>

        {notice && (
          <p role="status" className="border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-200">
            {notice}
          </p>
        )}

        {step === 'add' && (
          <div className="space-y-3">
            {/* Drag-and-drop is a pointer-only enhancement; the file input below is the keyboard path. */}
            <div
              role="presentation"
              onDragEnter={handleDrag}
              onDragLeave={handleDrag}
              onDragOver={handleDrag}
              onDrop={handleDrop}
              data-testid="bom-attach-dropzone"
              className={`border border-dashed p-6 text-center ${
                dragActive ? 'border-werco-navy-400 bg-werco-navy-600/10' : 'border-slate-600'
              }`}
            >
              <ArrowUpTrayIcon className="mx-auto mb-2 h-8 w-8 text-slate-400" />
              <p className="text-sm text-slate-300">Drop drawings, CAD files or documents here</p>
              <p className="mb-3 text-xs text-slate-500">
                Up to {BOM_ATTACH_MAX_FILES} files, 50 MB each. PDF files become drawings; DXF, DWG, STEP and IGES
                files become CAD.
              </p>
              <label htmlFor="bom-attach-files-input" className="btn-secondary cursor-pointer text-sm">
                Browse files
              </label>
              <input
                id="bom-attach-files-input"
                ref={fileInputRef}
                type="file"
                multiple
                accept={DOCUMENT_UPLOAD_ACCEPT}
                className="sr-only"
                onChange={e => {
                  if (e.target.files) addFiles(Array.from(e.target.files));
                  e.target.value = '';
                }}
              />
            </div>
            {addError && (
              <p role="alert" className="text-sm text-red-300">
                {addError}
              </p>
            )}
            {rows.length > 0 && (
              <ul className="divide-y divide-slate-700 border border-slate-700" aria-label="Files to attach">
                {rows.map(row => (
                  <li key={row.key} className="flex items-center justify-between gap-3 px-3 py-1.5 text-sm">
                    <span className="min-w-0 truncate">{row.file.name}</span>
                    <span className="flex shrink-0 items-center gap-3">
                      {row.problem ? (
                        <span className="text-xs text-red-300">{row.problem}</span>
                      ) : (
                        <span className="text-xs text-slate-400">{(row.file.size / 1024 / 1024).toFixed(2)} MB</span>
                      )}
                      <button
                        type="button"
                        onClick={() => removeRow(row.key)}
                        aria-label={`Remove ${row.file.name}`}
                        title={`Remove ${row.file.name}`}
                        className="text-slate-400 hover:text-red-400"
                      >
                        <XMarkIcon className="h-4 w-4" />
                      </button>
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={requestClose}>
                Cancel
              </Button>
              <Button onClick={() => setStep('review')} disabled={uploadable.length === 0}>
                Review matches
              </Button>
            </div>
          </div>
        )}

        {step !== 'add' && (
          <div className="space-y-3">
            {step === 'review' && revisionCount > 0 && (
              <div className="max-w-xl">
                <label htmlFor="bom-attach-shared-note" className="block text-xs font-medium text-slate-300">
                  Revision note (used by every new revision without its own note)
                </label>
                <input
                  id="bom-attach-shared-note"
                  type="text"
                  value={sharedNote}
                  onChange={e => setSharedNote(e.target.value)}
                  className="input"
                />
              </div>
            )}
            {step === 'review' && checkFailed && (
              <p role="alert" className="text-sm text-red-300">
                Some parts' documents could not be checked.{' '}
                <button type="button" className="underline" onClick={retryChecks}>
                  Retry the check
                </button>
              </p>
            )}
            {step === 'upload' && (
              <p role="status" className="text-sm text-slate-300">
                {counts.done} of {uploadable.length} uploaded
                {counts.failed > 0 ? ` · ${counts.failed} failed` : ''}
                {counts.conflict > 0 ? ` · ${counts.conflict} conflict${counts.conflict === 1 ? '' : 's'}` : ''}
                {running ? ' · uploading…' : ''}
              </p>
            )}
            <div className="max-h-[60vh] overflow-auto border border-slate-700">
              <table className="min-w-full divide-y divide-slate-700 text-sm">
                <thead className="bg-slate-800 text-left text-xs uppercase text-slate-400">
                  <tr>
                    <th className="px-2 py-1.5">File</th>
                    <th className="px-2 py-1.5">Find #</th>
                    <th className="px-2 py-1.5">BOM line</th>
                    <th className="px-2 py-1.5">Action</th>
                    <th className="px-2 py-1.5">Revision</th>
                    <th className="px-2 py-1.5">Note</th>
                    <th className="px-2 py-1.5">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-700 bg-fd-panel">
                  {rows.map(row => (
                    <ReviewRow
                      key={row.key}
                      row={row}
                      step={step}
                      item={row.lineId !== null ? itemById.get(row.lineId) : undefined}
                      lineOptions={lineOptions(row)}
                      documentTypes={documentTypes}
                      blocker={step === 'review' ? rowBlocker(row) : null}
                      sharedNote={sharedNote}
                      onPickLine={value => pickLine(row.key, value)}
                      onPickChoice={value => pickChoice(row.key, value)}
                      onChange={patch => updateRow(row.key, patch)}
                    />
                  ))}
                </tbody>
              </table>
            </div>
            <div className="flex flex-wrap items-center justify-end gap-2">
              {step === 'review' && (
                <>
                  {blockers.length > 0 && (
                    <span className="mr-auto text-xs text-amber-300">
                      {blockers.length} row{blockers.length === 1 ? ' needs' : 's need'} attention before upload.
                    </span>
                  )}
                  <Button variant="secondary" onClick={() => setStep('add')}>
                    Back
                  </Button>
                  <Button variant="secondary" onClick={requestClose}>
                    Cancel
                  </Button>
                  <Button onClick={() => setConfirmOpen(true)} disabled={!canUpload}>
                    Upload {uploadable.length} file{uploadable.length === 1 ? '' : 's'} to {partCount} part
                    {partCount === 1 ? '' : 's'}
                  </Button>
                </>
              )}
              {step === 'upload' && (
                <>
                  {counts.failed > 0 && (
                    <Button variant="secondary" onClick={retryFailed} disabled={running}>
                      Retry failed
                    </Button>
                  )}
                  <Button variant={running ? 'secondary' : 'primary'} onClick={requestClose}>
                    {running ? 'Cancel' : 'Close'}
                  </Button>
                </>
              )}
            </div>
          </div>
        )}
      </div>

      <ConfirmDialog
        open={confirmOpen}
        title="Attach files to BOM"
        message={
          `Upload ${uploadable.length} file${uploadable.length === 1 ? '' : 's'} to ${partCount} part` +
          `${partCount === 1 ? '' : 's'}: ${revisionCount} as new revision${revisionCount === 1 ? '' : 's'} of ` +
          `existing documents, ${uploadable.length - revisionCount} as new document` +
          `${uploadable.length - revisionCount === 1 ? '' : 's'}. There is no bulk undo.`
        }
        confirmLabel="Upload"
        variant="info"
        onConfirm={startUpload}
        onCancel={() => setConfirmOpen(false)}
      />
    </Modal>
  );
}

interface ReviewRowProps {
  row: AttachRow;
  step: Step;
  item: BOMItem | undefined;
  lineOptions: ComboBoxOption[];
  documentTypes: { value: string; label: string }[];
  blocker: string | null;
  sharedNote: string;
  onPickLine: (value: string) => void;
  onPickChoice: (value: string) => void;
  onChange: (patch: Partial<AttachRow>) => void;
}

function ReviewRow({
  row,
  step,
  item,
  lineOptions,
  documentTypes,
  blocker,
  sharedNote,
  onPickLine,
  onPickChoice,
  onChange,
}: ReviewRowProps) {
  const editable = step === 'review' && row.problem === null;
  const name = row.file.name;
  const predecessor = predecessorOf(row);
  const typeChoices = documentTypes.some(type => type.value === row.documentType)
    ? documentTypes
    : [...documentTypes, { value: row.documentType, label: row.documentType }];

  if (row.problem) {
    return (
      <tr>
        <td className="px-2 py-1.5 [overflow-wrap:anywhere]">{name}</td>
        <td colSpan={5} className="px-2 py-1.5 text-xs text-slate-500">
          Not uploaded
        </td>
        <td className="px-2 py-1.5 text-xs text-red-300">{row.problem}</td>
      </tr>
    );
  }

  return (
    <tr data-testid={`bom-attach-row-${name}`}>
      <td className="max-w-[14rem] px-2 py-1.5 align-top [overflow-wrap:anywhere]">{name}</td>
      <td className="px-2 py-1.5 align-top text-xs text-slate-400">{row.match.findNumber ?? '—'}</td>
      <td className="min-w-[16rem] px-2 py-1.5 align-top">
        {editable ? (
          <>
            <ComboBox
              options={lineOptions}
              value={row.lineId !== null ? String(row.lineId) : ''}
              onChange={onPickLine}
              placeholder={row.match.status === 'ambiguous' ? 'Choose a line…' : 'No match — choose a line…'}
              ariaLabel={`BOM line for ${name}`}
              className="input py-1 text-xs"
            />
            {row.match.status !== 'matched' && (
              <p className="mt-0.5 text-xs text-amber-300">{row.match.reason}</p>
            )}
          </>
        ) : item ? (
          <span className="text-xs">
            {item.find_number || item.item_number} · {item.component_part?.part_number} · {item.component_part?.name}
          </span>
        ) : (
          '—'
        )}
      </td>
      <td className="min-w-[14rem] px-2 py-1.5 align-top">
        {row.hits === null ? (
          <span className="text-xs text-slate-500">—</span>
        ) : editable ? (
          <div className="space-y-1">
            <select
              aria-label={`Action for ${name}`}
              value={row.choice}
              onChange={e => onPickChoice(e.target.value)}
              className="input py-1 text-xs"
            >
              {row.choice === '' && <option value="">Choose…</option>}
              {row.hits.map(doc => (
                <option key={doc.id} value={`rev:${doc.id}`}>
                  New revision of {doc.document_number} (Rev {doc.revision} → {nextRevisionLabelOrBlank(doc.revision) || '?'})
                </option>
              ))}
              <option value="new">New document</option>
            </select>
            {row.choice === 'new' && (
              <div className="flex gap-1">
                <select
                  aria-label={`Document type for ${name}`}
                  value={row.documentType}
                  onChange={e => onChange({ documentType: e.target.value })}
                  className="input w-28 py-1 text-xs"
                >
                  {typeChoices.map(type => (
                    <option key={type.value} value={type.value}>
                      {type.label}
                    </option>
                  ))}
                </select>
                <input
                  aria-label={`Title for ${name}`}
                  type="text"
                  value={row.title}
                  onChange={e => onChange({ title: e.target.value })}
                  className="input min-w-0 flex-1 py-1 text-xs"
                />
              </div>
            )}
            {predecessor && <p className="text-xs text-slate-400">Title stays “{predecessor.title}”.</p>}
          </div>
        ) : (
          <span className="text-xs">
            {predecessor ? `New revision of ${predecessor.document_number}` : `New document · ${row.title}`}
          </span>
        )}
      </td>
      <td className="w-24 px-2 py-1.5 align-top">
        {editable && row.hits !== null && row.choice !== '' ? (
          <input
            aria-label={`Revision for ${name}`}
            type="text"
            value={row.revision}
            onChange={e => onChange({ revision: e.target.value })}
            className="input py-1 text-xs"
          />
        ) : (
          <span className="text-xs">{row.revision || '—'}</span>
        )}
      </td>
      <td className="min-w-[10rem] px-2 py-1.5 align-top">
        {predecessor ? (
          editable ? (
            <input
              aria-label={`Revision note for ${name}`}
              type="text"
              value={row.note}
              placeholder={sharedNote.trim() ? sharedNote.trim() : 'Required'}
              onChange={e => onChange({ note: e.target.value })}
              className="input py-1 text-xs"
            />
          ) : (
            <span className="text-xs">{row.note.trim() || sharedNote.trim()}</span>
          )
        ) : (
          <span className="text-xs text-slate-500">—</span>
        )}
      </td>
      <td className="min-w-[9rem] px-2 py-1.5 align-top text-xs">
        {step === 'review' ? (
          blocker ? <span className="text-amber-300">{blocker}</span> : <span className="text-green-400">Ready</span>
        ) : (
          <>
            <span className={STATUS_CLASS[row.status]}>{STATUS_TEXT[row.status]}</span>
            {row.status === 'done' && row.result && (
              <span className="block text-slate-400">
                {row.result.document_number} Rev {row.result.revision}
              </span>
            )}
            {row.message && <span className="block text-slate-400 [overflow-wrap:anywhere]">{row.message}</span>}
          </>
        )}
      </td>
    </tr>
  );
}

export default BOMAttachFilesModal;
