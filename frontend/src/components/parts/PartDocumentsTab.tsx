/**
 * Part Detail → Documents: the part's documents, one row per document (its latest VISIBLE
 * revision), read through `GET /documents?part_id=&latest_only=true`.
 *
 * Visibility is the server's: the list endpoint already filters by `visible_documents_clause`,
 * and `latest_only` judges "latest" among visible rows only, so this tab never sees, counts or
 * hints at a document the viewer cannot open. There is deliberately no part-documents endpoint
 * of its own.
 *
 * A row opens the existing DocumentDetail (preview, history, new revision) through
 * `onOpenDocument`, which Part Detail turns into `?document=<id>`. Upload uses the shared
 * DocumentUploadModal locked to this part; when the server raises the access level (an
 * export-controlled customer's part), the modal's warning toast says so, because the uploader
 * may then not see the document in this list.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowUpTrayIcon, DocumentTextIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { Part } from '../../types';
import { DataTable, DataTableColumn, Button } from '../ui';
import { DocumentAccessBadge } from '../documents/DocumentAccessBadge';
import { DocumentUploadModal, type DocumentUploadTypeChoice } from '../documents/DocumentUploadModal';
import { documentAccessLevel, type DocumentAccessLevel } from '../../types/documentAccess';
import { formatCentralDate } from '../../utils/centralTime';

/** The fields of a `GET /documents` row this tab reads. */
export interface PartDocumentRow {
  id: number;
  document_number: string;
  revision: string;
  title: string;
  document_type: string;
  file_name?: string | null;
  status?: string;
  created_at: string;
  access_level?: DocumentAccessLevel;
}

/** Enough for one page of a part's documents; a part with more is an outlier worth a search. */
export const PART_DOCUMENTS_LIMIT = 200;

interface PartDocumentsTabProps {
  part: Part;
  /** `canUploadDocuments` (role, or the Engineering grant). */
  canUpload: boolean;
  onOpenDocument: (documentId: number) => void;
  /** Bumped by the page when DocumentDetail saves (e.g. a new revision), to re-read the list. */
  reloadKey?: number;
}

export function PartDocumentsTab({ part, canUpload, onOpenDocument, reloadKey = 0 }: PartDocumentsTabProps) {
  const [rows, setRows] = useState<PartDocumentRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [documentTypes, setDocumentTypes] = useState<DocumentUploadTypeChoice[]>([]);

  // Newest request wins: a reload (upload, revision saved) can overlap an earlier one, and an
  // older answer arriving last must not overwrite the newer list.
  const requestSeq = useRef(0);
  const load = useCallback(async () => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setError(false);
    try {
      const data = await api.getDocuments({ part_id: part.id, latest_only: true, limit: PART_DOCUMENTS_LIMIT });
      if (seq === requestSeq.current) setRows(Array.isArray(data) ? data : []);
    } catch {
      if (seq === requestSeq.current) setError(true);
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [part.id]);

  useEffect(() => {
    void load();
  }, [load, reloadKey]);

  // Type choices are only needed by the upload form, so only an uploader reads them.
  useEffect(() => {
    if (!canUpload) return;
    let active = true;
    api
      .getDocumentTypes()
      .then(types => {
        if (active) setDocumentTypes(Array.isArray(types) ? types : []);
      })
      .catch(() => {
        if (active) setDocumentTypes([]);
      });
    return () => {
      active = false;
    };
  }, [canUpload]);

  const uploadParts = useMemo(
    () => [{ id: part.id, part_number: part.part_number, name: part.name }],
    [part.id, part.part_number, part.name]
  );

  const columns = useMemo<Array<DataTableColumn<PartDocumentRow>>>(
    () => [
      {
        key: 'document',
        header: 'Document',
        sortable: true,
        accessor: doc => doc.document_number,
        csv: doc => doc.document_number,
        render: doc => (
          <div className="min-w-0">
            <div className="font-mono text-sm font-semibold text-white">{doc.document_number}</div>
            <div className="truncate text-xs text-slate-400" title={doc.title}>
              {doc.title}
            </div>
          </div>
        ),
      },
      {
        key: 'revision',
        header: 'Rev',
        sortable: true,
        accessor: doc => doc.revision,
        render: doc => <span className="tabular-nums">{doc.revision}</span>,
      },
      {
        key: 'type',
        header: 'Type',
        sortable: true,
        accessor: doc => doc.document_type,
        csv: doc => doc.document_type.replace(/_/g, ' '),
        render: doc => <span className="capitalize">{doc.document_type.replace(/_/g, ' ')}</span>,
      },
      {
        key: 'access',
        header: 'Access',
        render: doc => <DocumentAccessBadge level={documentAccessLevel(doc)} showStandard />,
      },
      {
        key: 'file',
        header: 'File',
        accessor: doc => doc.file_name ?? '',
        render: doc => <span className="text-sm">{doc.file_name || '-'}</span>,
      },
      {
        key: 'uploaded',
        header: 'Uploaded',
        sortable: true,
        accessor: doc => doc.created_at,
        csv: doc => formatCentralDate(doc.created_at),
        render: doc => <span className="text-sm">{formatCentralDate(doc.created_at)}</span>,
      },
    ],
    []
  );

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-slate-400">Latest revision of each document linked to {part.part_number}.</p>
        {canUpload && (
          <Button variant="primary" size="sm" onClick={() => setUploadOpen(true)} className="flex items-center gap-2">
            <ArrowUpTrayIcon className="h-4 w-4" aria-hidden="true" />
            Upload Document
          </Button>
        )}
      </div>

      <DataTable
        columns={columns}
        data={rows}
        rowKey={doc => doc.id}
        onRowClick={doc => onOpenDocument(doc.id)}
        defaultSort={{ key: 'document', dir: 'asc' }}
        loading={loading}
        error={error}
        onRetry={() => void load()}
        dense
        empty={{
          icon: DocumentTextIcon,
          title: 'No documents',
          description: canUpload
            ? 'Upload a drawing or other document for this part.'
            : 'No documents to show for this part.',
          action: canUpload ? { label: 'Upload Document', onClick: () => setUploadOpen(true) } : undefined,
        }}
      />

      {canUpload && (
        <DocumentUploadModal
          open={uploadOpen}
          onClose={() => setUploadOpen(false)}
          parts={uploadParts}
          documentTypes={documentTypes}
          lockedPartId={part.id}
          onUploaded={() => void load()}
        />
      )}
    </div>
  );
}

export default PartDocumentsTab;
