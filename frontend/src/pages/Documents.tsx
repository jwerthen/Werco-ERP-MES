import React, { useEffect, useState, useCallback, useMemo } from 'react';
import api from '../services/api';
import { usePermissions } from '../hooks/usePermissions';
import { canUploadDocuments, canDeleteDocuments, canManageDocumentAccess } from '../utils/recordWriteAccess';
import { useSearchParams } from 'react-router-dom';
import DocumentDetail from '../components/operations/DocumentDetail';
import { DocumentAccessBadge } from '../components/documents/DocumentAccessBadge';
import DocumentAccessReviewPanel from '../components/documents/DocumentAccessReviewPanel';
import {
  DOCUMENT_ACCESS_DESCRIPTIONS,
  DOCUMENT_ACCESS_LABELS,
  DOCUMENT_ACCESS_LEVELS,
  documentAccessLevel,
  isDocumentAccessLevel,
  accessLevelRaisedNotice,
  serverRaisedAccessLevel,
  type DocumentAccessLevel,
  type DocumentUploadResult,
} from '../types/documentAccess';
import { useDebouncedValue } from '../hooks/useDebouncedValue';
import { Modal } from '../components/ui/Modal';
import { FormField } from '../components/ui/FormField';
import { ConfirmDialog, useToast, DataTable, DataTableColumn, MobileDataCard } from '../components/ui';
import { formatCentralDate } from '../utils/centralTime';
import {
  ArrowUpTrayIcon,
  ArrowDownTrayIcon,
  TrashIcon,
  MagnifyingGlassIcon,
  DocumentTextIcon,
  ShieldExclamationIcon,
} from '@heroicons/react/24/outline';

interface Document {
  id: number;
  document_number: string;
  revision: string;
  title: string;
  document_type: string;
  description?: string;
  part_id?: number;
  part?: { part_number: string; name: string };
  work_order_id?: number;
  vendor_id?: number;
  file_name?: string;
  file_size?: number;
  mime_type?: string;
  status: string;
  created_at: string;
  /** Absent only from an API without migration 131; read through documentAccessLevel(). */
  access_level?: DocumentAccessLevel;
}

interface Part {
  id: number;
  part_number: string;
  name: string;
}

interface DocumentType {
  value: string;
  label: string;
}

const typeIcons: Record<string, string> = {
  drawing: '📐',
  // CAD / DXF source (label comes from /documents/types/list). Never the floor's drawing:
  // the shop-floor pick stays DRAWING-only because the kiosk renders PDFs only.
  cad: '🧊',
  specification: '📋',
  work_instruction: '📝',
  inspection_plan: '🔍',
  certificate: '📜',
  material_cert: '🏭',
  procedure: '📖',
  quality_record: '✅',
  ncr: '⚠️',
  car: '🔧',
  fai: '📊',
  other: '📄',
};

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

const formatFileSize = (bytes?: number) => {
  if (!bytes) return '-';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
};

export default function Documents() {
  const { role, isSuperuser, engineeringAuthorized } = usePermissions();
  const actor = { role, is_superuser: isSuperuser, engineering_authorized: engineeringAuthorized };
  // Upload / new revision also opens to the per-user Engineering grant (POST /documents/upload is
  // require_role_or_engineering); delete and access level stay role-only.
  const canPublish = canUploadDocuments(actor);
  const canDelete = canDeleteDocuments(actor);
  const canManageAccess = canManageDocumentAccess(actor);
  const { showToast } = useToast();
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [searchParams, setSearchParams] = useSearchParams();
  const detailId = Number(searchParams.get('document') || 0);
  const selectDocument = useCallback(
    (id: number) => {
      const next = new URLSearchParams(searchParams);
      if (id) next.set('document', String(id));
      else next.delete('document');
      setSearchParams(next);
    },
    [searchParams, setSearchParams]
  );
  // The access filter and the review panel survive a reload, like the open document.
  const accessParam = searchParams.get('access');
  const accessFilter: DocumentAccessLevel | '' = isDocumentAccessLevel(accessParam) ? accessParam : '';
  const showReview = canManageAccess && searchParams.get('review') === '1';
  const setParam = useCallback(
    (key: string, value: string) => {
      const next = new URLSearchParams(searchParams);
      if (value) next.set(key, value);
      else next.delete(key);
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams]
  );
  // Bumped after a save so an open access review re-reads (a changed level can clear a row).
  const [reviewReloadKey, setReviewReloadKey] = useState(0);
  const [documents, setDocuments] = useState<Document[]>([]);
  const [parts, setParts] = useState<Part[]>([]);
  const [documentTypes, setDocumentTypes] = useState<DocumentType[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [search, setSearch] = useState(searchParams.get('search') || '');
  useEffect(() => setSearch(searchParams.get('search') || ''), [searchParams]);
  const debouncedSearch = useDebouncedValue(search, 250);
  const [filterType, setFilterType] = useState('');
  const [showUploadModal, setShowUploadModal] = useState(false);
  const [deleteDocTarget, setDeleteDocTarget] = useState<number | null>(null);
  const [deleteDocPending, setDeleteDocPending] = useState(false);

  const [uploadForm, setUploadForm] = useState({
    title: '',
    document_type: 'drawing',
    description: '',
    part_id: 0,
    revision: 'A',
    access_level: 'standard' as DocumentAccessLevel,
    file: null as File | null,
  });
  const partsById = useMemo(() => new Map(parts.map(part => [part.id, part])), [parts]);
  const partRequiredPhrase = PART_REQUIRED_TYPE_PHRASES[uploadForm.document_type];
  const partRequired = partRequiredPhrase !== undefined;

  useEffect(() => {
    let active = true;
    Promise.all([api.getParts({ active_only: false, item_group: 'all' }), api.getDocumentTypes()])
      .then(([partRows, types]) => {
        if (active) {
          setParts(partRows);
          setDocumentTypes(types);
        }
      })
      .catch(() => {
        if (active) showToast('error', 'Document type or part choices could not be loaded. Reload to retry.');
      });
    return () => {
      active = false;
    };
  }, [showToast]);

  const loadData = useCallback(async () => {
    setLoading(true);
    setLoadError(false);
    try {
      const docsRes = await api.getDocuments({ document_type: filterType || undefined });
      setDocuments(docsRes);
    } catch (err) {
      console.error('Failed to load documents:', err);
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, [filterType]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canPublish) return;
    if (!uploadForm.file) {
      showToast('error', 'Please select a file');
      return;
    }
    if (partRequiredPhrase && !partsById.has(uploadForm.part_id)) {
      setActionError(`Select the associated part before uploading ${partRequiredPhrase.this} so it can be found by part number.`);
      return;
    }

    const formData = new FormData();
    formData.append('file', uploadForm.file);
    formData.append('title', uploadForm.title);
    formData.append('document_type', uploadForm.document_type);
    formData.append('description', uploadForm.description);
    formData.append('revision', uploadForm.revision);
    formData.append('access_level', uploadForm.access_level);
    // Only a part from the loaded list is ever sent; "no part" sends nothing (company-wide).
    if (partsById.has(uploadForm.part_id)) {
      formData.append('part_id', uploadForm.part_id.toString());
    }

    if (actionBusy) return;
    setActionBusy(true);
    setActionError('');
    try {
      const saved = (await api.uploadDocument(formData)) as DocumentUploadResult;
      const requested = uploadForm.access_level;
      setShowUploadModal(false);
      setUploadForm({
        title: '',
        document_type: 'drawing',
        description: '',
        part_id: 0,
        revision: 'A',
        access_level: 'standard',
        file: null,
      });
      if (saved && serverRaisedAccessLevel(requested, saved)) {
        // The upload succeeded, but not at the level asked for: say so until dismissed.
        showToast('warning', accessLevelRaisedNotice('Document uploaded', requested, saved));
      } else {
        showToast('success', 'Document uploaded');
      }
      loadData();
      setReviewReloadKey(n => n + 1);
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
    }
  };

  const handleDownload = useCallback(
    async (doc: Document) => {
      try {
        const response = await api.downloadDocument(doc.id);
        const url = window.URL.createObjectURL(new Blob([response]));
        const link = document.createElement('a');
        link.href = url;
        link.setAttribute('download', doc.file_name || 'document');
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => window.URL.revokeObjectURL(url), 1000);
      } catch {
        showToast('error', 'Failed to download document');
      }
    },
    [showToast]
  );

  const handleDelete = useCallback((docId: number) => {
    setDeleteDocTarget(docId);
  }, []);

  const handleConfirmDelete = useCallback(async () => {
    if (!canDelete || deleteDocTarget === null || deleteDocPending) return;
    setDeleteDocPending(true);
    try {
      await api.deleteDocument(deleteDocTarget);
      showToast('success', 'Document deleted');
      loadData();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Failed to delete');
    } finally {
      setDeleteDocPending(false);
      setDeleteDocTarget(null);
    }
  }, [canDelete, deleteDocTarget, deleteDocPending, showToast, loadData]);

  const filteredDocs = useMemo(() => {
    const leveled = accessFilter ? documents.filter(doc => documentAccessLevel(doc) === accessFilter) : documents;
    if (!debouncedSearch) return leveled;
    const searchLower = debouncedSearch.toLowerCase();
    return leveled.filter(
      doc =>
        doc.document_number.toLowerCase().includes(searchLower) ||
        doc.title.toLowerCase().includes(searchLower) ||
        doc.file_name?.toLowerCase().includes(searchLower) ||
        doc.part?.part_number.toLowerCase().includes(searchLower) ||
        (doc.part_id ? partsById.get(doc.part_id)?.part_number.toLowerCase().includes(searchLower) : false)
    );
  }, [documents, debouncedSearch, partsById, accessFilter]);
  const filteredCount = filteredDocs.length;

  const partNumberFor = useCallback(
    (doc: Document) => doc.part?.part_number || (doc.part_id ? partsById.get(doc.part_id)?.part_number || '-' : '-'),
    [partsById]
  );

  const columns = useMemo<Array<DataTableColumn<Document>>>(
    () => [
      {
        key: 'document',
        header: 'Document',
        sortable: true,
        accessor: doc => doc.title,
        csv: doc => `${doc.title} (${doc.document_number} Rev ${doc.revision})`,
        render: doc => (
          <div className="flex items-center">
            <span className="text-2xl mr-3">{typeIcons[doc.document_type] || '📄'}</span>
            <div className="min-w-0 max-w-xs">
              <button type="button" className="text-left font-medium line-clamp-2 break-words hover:line-clamp-none focus:line-clamp-none" title={doc.title} onClick={event => { event.stopPropagation(); selectDocument(doc.id); }}>{doc.title}</button>
              <div className="text-sm text-slate-400">
                {doc.document_number} Rev {doc.revision}
              </div>
            </div>
          </div>
        ),
      },
      {
        key: 'type',
        header: 'Type',
        sortable: true,
        accessor: doc => doc.document_type,
        csv: doc => doc.document_type.replace(/_/g, ' '),
        render: doc => <span className="capitalize">{doc.document_type.replace('_', ' ')}</span>,
      },
      {
        key: 'access',
        header: 'Access',
        sortable: true,
        accessor: doc => DOCUMENT_ACCESS_LEVELS.indexOf(documentAccessLevel(doc)),
        csv: doc => DOCUMENT_ACCESS_LABELS[documentAccessLevel(doc)],
        render: doc => <DocumentAccessBadge level={documentAccessLevel(doc)} showStandard />,
      },
      {
        key: 'file',
        header: 'File',
        sortable: true,
        accessor: doc => doc.file_name ?? '',
        csv: doc => doc.file_name ?? '',
        render: doc => (
          <>
            <div className="text-sm">{doc.file_name || '-'}</div>
            <div className="text-xs text-slate-400">{formatFileSize(doc.file_size)}</div>
          </>
        ),
      },
      {
        key: 'part',
        header: 'Part',
        sortable: true,
        accessor: doc => partNumberFor(doc),
        render: doc => <span className="text-sm font-mono font-semibold">{partNumberFor(doc)}</span>,
      },
      {
        key: 'uploaded',
        header: 'Uploaded',
        sortable: true,
        accessor: doc => doc.created_at,
        csv: doc => formatCentralDate(doc.created_at),
        render: doc => <span className="text-sm">{formatCentralDate(doc.created_at)}</span>,
      },
      {
        key: 'actions',
        header: 'Actions',
        align: 'center',
        render: doc => (
          <div className="flex items-center justify-center gap-2">
            <button
              onClick={e => {
                e.stopPropagation();
                selectDocument(doc.id);
              }}
              className="btn-primary btn-sm whitespace-nowrap"
            >
              Preview / History
            </button>
            <button
              onClick={e => {
                e.stopPropagation();
                handleDownload(doc);
              }}
              className="btn-secondary btn-sm"
              title="Download"
              aria-label="Download document"
            >
              <ArrowDownTrayIcon className="h-5 w-5" aria-hidden="true" />
            </button>
            {canDelete && (
              <button
                onClick={e => {
                  e.stopPropagation();
                  handleDelete(doc.id);
                }}
                className="ml-2 border-l border-slate-600 pl-3 text-red-300 hover:text-red-200"
                title="Review and confirm deletion"
                aria-label="Delete document"
              >
                <TrashIcon className="h-5 w-5" aria-hidden="true" />
              </button>
            )}
          </div>
        ),
      },
    ],
    [canDelete, partNumberFor, handleDownload, handleDelete, selectDocument]
  );

  const renderMobileCard = useCallback(
    (doc: Document) => (
      <MobileDataCard
        title={doc.title}
        onClick={() => selectDocument(doc.id)}
        subtitle={`${doc.document_number} Rev ${doc.revision}`}
        badge={<span className="text-xl">{typeIcons[doc.document_type] || '📄'}</span>}
        fields={[
          { label: 'Type', value: <span className="capitalize">{doc.document_type.replace('_', ' ')}</span> },
          { label: 'Access', value: <DocumentAccessBadge level={documentAccessLevel(doc)} showStandard /> },
          { label: 'Part', value: partNumberFor(doc) },
          { label: 'File', value: doc.file_name || '-', fullWidth: true },
          { label: 'Size', value: formatFileSize(doc.file_size) },
          { label: 'Uploaded', value: formatCentralDate(doc.created_at) },
        ]}
        actions={
          <>
            <button type="button" className="btn-primary btn-sm" onClick={event => { event.stopPropagation(); selectDocument(doc.id); }}>Preview / History</button>
            <button
              onClick={event => { event.stopPropagation(); handleDownload(doc); }}
              className="btn-secondary btn-sm"
            >
              <ArrowDownTrayIcon className="h-4 w-4" /> Download
            </button>
            {canDelete && (
              <button
                onClick={event => { event.stopPropagation(); handleDelete(doc.id); }}
                className="ml-2 inline-flex items-center gap-1 border-l border-slate-600 pl-3 text-xs text-red-300 hover:text-red-200"
                title="Review and confirm deletion"
              >
                <TrashIcon className="h-4 w-4" /> Delete
              </button>
            )}
          </>
        }
      />
    ),
    [canDelete, partNumberFor, handleDownload, handleDelete, selectDocument]
  );

  return (
    <div className="space-y-6">
      {detailId > 0 && (
        <DocumentDetail
          id={detailId}
          onClose={() => selectDocument(0)}
          onSelect={selectDocument}
          onSaved={() => {
            loadData();
            setReviewReloadKey(n => n + 1);
          }}
        />
      )}
      <div className="flex flex-wrap justify-between items-center gap-3">
        <h1 className="text-2xl font-bold text-white">Documents</h1>
        <div className="flex flex-wrap items-center gap-2">
          {canManageAccess && (
            <button
              type="button"
              onClick={() => setParam('review', showReview ? '' : '1')}
              className="btn-secondary flex items-center"
              aria-pressed={showReview}
            >
              <ShieldExclamationIcon className="h-5 w-5 mr-2" aria-hidden="true" />
              Access review
            </button>
          )}
          {canPublish && (
            <button onClick={() => setShowUploadModal(true)} className="btn-primary flex items-center">
              <ArrowUpTrayIcon className="h-5 w-5 mr-2" />
              Upload Document
            </button>
          )}
        </div>
      </div>

      {showReview && (
        <DocumentAccessReviewPanel
          onOpenDocument={selectDocument}
          onClose={() => setParam('review', '')}
          reloadKey={reviewReloadKey}
        />
      )}

      {/* Filters */}
      <div className="flex flex-col sm:flex-row gap-4">
        <div className="relative flex-1">
          <MagnifyingGlassIcon className="h-5 w-5 absolute left-3 top-1/2 transform -translate-y-1/2 text-slate-400" />
          <input
            type="text"
            placeholder="Search documents..."
            aria-label="Search documents"
            value={search}
            onChange={e => setSearch(e.target.value)}
            className="input pl-10"
          />
        </div>
        <select value={filterType} onChange={e => setFilterType(e.target.value)} className="input w-full sm:w-48">
          <option value="">All Types</option>
          {documentTypes.map(t => (
            <option key={t.value} value={t.value}>
              {t.label}
            </option>
          ))}
        </select>
        <select
          value={accessFilter}
          onChange={e => setParam('access', e.target.value)}
          className="input w-full sm:w-48"
          aria-label="Filter by access level"
        >
          <option value="">All access levels</option>
          {DOCUMENT_ACCESS_LEVELS.map(level => (
            <option key={level} value={level}>
              {DOCUMENT_ACCESS_LABELS[level]}
            </option>
          ))}
        </select>
      </div>
      <div className="flex items-center gap-2 text-sm text-slate-400">
        <span>Showing</span>
        <span className="px-2 py-1 rounded-full bg-slate-800/50 text-slate-300 font-medium">{filteredCount}</span>
        <span>of</span>
        <span className="px-2 py-1 rounded-full bg-slate-800/50 text-slate-300 font-medium">{documents.length}</span>
        <span>documents</span>
      </div>

      {/* Documents Table */}
      <DataTable
        columns={columns}
        data={filteredDocs}
        rowKey={doc => doc.id}
        onRowClick={doc => selectDocument(doc.id)}
        defaultSort={{ key: 'uploaded', dir: 'desc' }}
        pageSize={25}
        loading={loading}
        error={loadError}
        onRetry={loadData}
        csvExport={{ filename: 'documents' }}
        mobileCards={renderMobileCard}
        empty={{
          icon: DocumentTextIcon,
          title: search || filterType || accessFilter ? 'No matching documents' : 'No documents',
          description:
            search || filterType || accessFilter
              ? 'Try adjusting your search, type or access filter.'
              : 'Upload a document to get started.',
          action:
            search || filterType || accessFilter || !canPublish
              ? undefined
              : { label: 'Upload Document', onClick: () => setShowUploadModal(true) },
        }}
      />

      {/* Upload Modal */}
      <Modal open={canPublish && showUploadModal} onClose={() => setShowUploadModal(false)} size="md" closeOnBackdrop={false}>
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
                <option value="">{partRequired ? 'Select the associated part' : 'No part (company-wide document)'}</option>
                {parts.map(p => (
                  <option key={p.id} value={p.id}>
                    {p.part_number} - {p.name}
                  </option>
                ))}
              </select>
            )}
          </FormField>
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
            <button type="button" onClick={() => setShowUploadModal(false)} className="btn-secondary">
              Cancel
            </button>
            <button disabled={actionBusy} type="submit" className="btn-primary">
              Upload
            </button>
          </div>
        </form>
      </Modal>

      {/* Delete document confirm */}
      <ConfirmDialog
        open={canDelete && deleteDocTarget !== null}
        title="Delete Document"
        message="Delete this document?"
        confirmLabel="Delete"
        pending={deleteDocPending}
        variant="danger"
        onConfirm={handleConfirmDelete}
        onCancel={() => {
          if (!deleteDocPending) setDeleteDocTarget(null);
        }}
      />
    </div>
  );
}
