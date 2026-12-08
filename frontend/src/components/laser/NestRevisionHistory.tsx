/**
 * A laser nest's change record (migration 138): every replacement, newest first.
 *
 * Each entry says when and by whom, Rev X -> Rev Y, the reason and the notes, every
 * field that changed (old -> new), and the old and new nest PDF. A PDF the viewer may
 * not open arrives with a null id (the server's document-access rule) and renders as
 * plain "not available" text — never a link that would 404.
 *
 * Two sources: a work-order nest's history is read from
 * `GET /laser-nests/{id}/revisions`; a template nest's history already rides on the
 * `GET /work-order-templates/{id}/nests` response and is passed in. Pure read.
 *
 * Mount only while open: closing releases the read and any open PDF preview.
 */

import React, { useCallback, useEffect, useId, useState } from 'react';
import { ClockIcon, EyeIcon, XMarkIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { Button, EmptyState, ErrorState, Modal } from '../ui';
import WorkOrderPdfPreviewModal from '../workorders/WorkOrderPdfPreviewModal';
import { formatCentralDateTime } from '../../utils/centralTime';
import { serverErrorDetail } from '../workorders/copyPlanSkips';
import {
  formatNestFieldValue,
  isRevisedNest,
  nestFieldLabel,
  nestReasonLabel,
  nestRevisionLabel,
} from '../../utils/nestRevision';
import type { LaserNestRevision, LaserNestRevisionDocumentFacts } from '../../types';

export interface NestRevisionHistoryProps {
  /** The nest as named in the title, e.g. "CNC# 4471". */
  title: string;
  /** A work-order nest: its history is read from the server. */
  laserNestId?: number;
  /** A template nest: its history, already loaded (newest first). */
  revisions?: LaserNestRevision[];
  /**
   * The nest's current revision label. A nest copied from a job or template that had
   * already been replaced carries its label (e.g. "C") with no history of its own; the
   * empty state then says so instead of claiming the nest was never replaced.
   */
  currentRevision?: string | null;
  onClose: () => void;
}

interface PdfTarget {
  documentId: number;
  fileName: string;
  title: string;
}

function documentFacts(revision: LaserNestRevision, side: 'old' | 'new'): LaserNestRevisionDocumentFacts | null {
  const block = revision.changed_fields?.document;
  const facts = block?.[side];
  if (facts && typeof facts === 'object') return facts as LaserNestRevisionDocumentFacts;
  return null;
}

function runsAtReplacement(revision: LaserNestRevision): string | null {
  if (revision.runs_completed_at_replacement == null && revision.planned_runs_at_replacement == null) return null;
  const done = Number(revision.runs_completed_at_replacement ?? 0);
  const planned = revision.planned_runs_at_replacement;
  const status = revision.operation_status_at_replacement
    ? ` (operation ${revision.operation_status_at_replacement.replace(/_/g, ' ')})`
    : '';
  const runs = planned != null ? `${done} of ${planned} runs` : `${done} runs`;
  return `${runs} recorded when replaced${status}${revision.runs_started_acknowledged ? ' — acknowledged' : ''}.`;
}

function RevisionPdfCell({
  revision,
  side,
  onView,
}: {
  revision: LaserNestRevision;
  side: 'old' | 'new';
  onView: (target: PdfTarget) => void;
}) {
  const id = side === 'old' ? revision.old_document_id : revision.new_document_id;
  const fileName = side === 'old' ? revision.old_document_file_name : revision.new_document_file_name;
  if (id != null) {
    const facts = documentFacts(revision, side);
    const name = fileName || facts?.file_name || 'Nest PDF';
    const docRev = facts?.revision ? ` (doc rev ${facts.revision})` : '';
    return (
      <span className="inline-flex min-w-0 flex-wrap items-center gap-1.5">
        <span className="break-all">
          {name}
          {docRev}
        </span>
        <button
          type="button"
          aria-haspopup="dialog"
          aria-label={`View ${side === 'old' ? 'old' : 'new'} PDF ${name}`}
          onClick={() =>
            onView({
              documentId: id,
              fileName: name,
              title: `${revision.nest_label} — Rev ${side === 'old' ? revision.previous_revision_label : revision.revision_label}`,
            })
          }
          className="inline-flex items-center gap-1 rounded-sm border border-fd-line px-1.5 py-0.5 text-xs text-fd-blue hover:border-fd-line-bright focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-fd-blue"
        >
          <EyeIcon className="h-3.5 w-3.5" aria-hidden="true" />
          View
        </button>
      </span>
    );
  }
  // No id: either there was no PDF on that side (the recorded side is null), or the
  // viewer may not open it (the side is recorded, its id withheld).
  const block = revision.changed_fields?.document;
  if (block && block[side] === null) {
    return <span className="text-fd-mute">None</span>;
  }
  // The recorded document row is gone (the server marks it `missing`), as opposed to
  // one that exists but sits above this viewer's access level.
  if (documentFacts(revision, side)?.missing) {
    return (
      <span className="text-fd-mute">{side === 'old' ? 'previous PDF no longer exists' : 'PDF no longer exists'}</span>
    );
  }
  return <span className="text-fd-mute">not available</span>;
}

function RevisionEntry({ revision, onView }: { revision: LaserNestRevision; onView: (target: PdfTarget) => void }) {
  const fieldChanges = Object.entries(revision.changed_fields || {}).filter(([field]) => field !== 'document');
  const runs = runsAtReplacement(revision);
  return (
    <li data-testid={`nest-revision-${revision.id}`} className="rounded-sm border border-fd-line bg-fd-sunken p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-sm font-bold text-fd-ink">
            Rev {revision.previous_revision_label} → Rev {revision.revision_label}
          </span>
          <span className="rounded-sm border border-fd-line bg-fd-panel px-1.5 py-0.5 text-xs font-medium text-fd-body">
            {nestReasonLabel(revision.reason_code)}
          </span>
        </div>
        <div className="text-right text-xs text-fd-mute">
          <div className="tabular-nums">{formatCentralDateTime(revision.created_at)}</div>
          <div>{revision.created_by_name ? `by ${revision.created_by_name}` : 'by an unknown user'}</div>
        </div>
      </div>

      {(revision.work_order_number || revision.subject_type === 'template_nest') && (
        <p className="mt-1 text-xs text-fd-mute">
          {revision.subject_type === 'template_nest'
            ? 'Changed in the template’s stored plan'
            : `On work order ${revision.work_order_number}`}
          {revision.applied_from_revision_id != null ? ' — applied from a work order nest replacement' : ''}
        </p>
      )}

      <p className="mt-2 whitespace-pre-wrap break-words text-sm text-fd-body">{revision.change_notes}</p>

      <table className="mt-2 w-full table-fixed text-left text-xs">
        <caption className="sr-only">
          What changed from Rev {revision.previous_revision_label} to Rev {revision.revision_label}
        </caption>
        <thead>
          <tr className="text-fd-mute">
            <th scope="col" className="w-28 py-1 pr-2 font-medium">
              Field
            </th>
            <th scope="col" className="py-1 pr-2 font-medium">
              Before
            </th>
            <th scope="col" className="py-1 font-medium">
              After
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-fd-line/60">
          {fieldChanges.map(([field, change]) => (
            <tr key={field}>
              <th scope="row" className="py-1 pr-2 font-medium text-fd-mute">
                {nestFieldLabel(field)}
              </th>
              <td className="break-words py-1 pr-2 font-mono text-fd-body">{formatNestFieldValue(change?.old)}</td>
              <td className="break-words py-1 font-mono text-fd-ink">{formatNestFieldValue(change?.new)}</td>
            </tr>
          ))}
          <tr>
            <th scope="row" className="py-1 pr-2 font-medium text-fd-mute">
              {nestFieldLabel('document')}
            </th>
            <td className="py-1 pr-2 text-fd-body">
              <RevisionPdfCell revision={revision} side="old" onView={onView} />
            </td>
            <td className="py-1 text-fd-ink">
              <RevisionPdfCell revision={revision} side="new" onView={onView} />
            </td>
          </tr>
        </tbody>
      </table>
      {fieldChanges.length === 0 && <p className="mt-1 text-xs text-fd-mute">No nest fields changed — new PDF only.</p>}
      {runs && <p className="mt-1 text-xs text-fd-mute">{runs}</p>}
    </li>
  );
}

export default function NestRevisionHistory({
  title,
  laserNestId,
  revisions,
  currentRevision,
  onClose,
}: NestRevisionHistoryProps) {
  const titleId = useId();
  const fetchFromServer = revisions === undefined && laserNestId != null;
  const [loaded, setLoaded] = useState<LaserNestRevision[] | null>(revisions ?? null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [pdf, setPdf] = useState<PdfTarget | null>(null);

  useEffect(() => {
    if (!fetchFromServer || laserNestId == null) {
      setLoaded(revisions ?? []);
      return;
    }
    let cancelled = false;
    setLoaded(null);
    setError(null);
    api
      .getLaserNestRevisions(laserNestId)
      .then(result => {
        if (!cancelled) setLoaded(result.revisions ?? []);
      })
      .catch(err => {
        if (!cancelled) setError(serverErrorDetail(err, 'Could not load this nest’s change history.'));
      });
    return () => {
      cancelled = true;
    };
  }, [fetchFromServer, laserNestId, revisions, attempt]);

  const retry = useCallback(() => setAttempt(value => value + 1), []);

  return (
    <>
      <Modal open onClose={onClose} size="3xl" padded={false} scroll={false} ariaLabelledBy={titleId}>
        <div className="flex items-start justify-between gap-3 border-b border-fd-line px-4 py-3 sm:px-6">
          <div className="min-w-0">
            <h2 id={titleId} className="break-words text-lg font-semibold text-fd-ink">
              Change history — {title}
            </h2>
            <p className="text-sm text-fd-mute">Every replacement of this nest, newest first.</p>
          </div>
          <Button variant="secondary" size="sm" onClick={onClose} aria-label="Close change history">
            <XMarkIcon className="h-5 w-5" aria-hidden="true" />
          </Button>
        </div>
        <div className="max-h-[70vh] overflow-y-auto p-4 sm:px-6">
          {error ? (
            <ErrorState title="Could not load the change history" message={error} onRetry={retry} />
          ) : loaded === null ? (
            <div role="status" className="py-8 text-center text-sm text-fd-mute">
              Loading change history…
            </div>
          ) : loaded.length === 0 ? (
            isRevisedNest(currentRevision) ? (
              <EmptyState
                icon={ClockIcon}
                title={`Rev ${nestRevisionLabel(currentRevision)} — revised before this job was created`}
                description="This nest arrived already revised (copied from an earlier job or template). No changes have been recorded on this job."
              />
            ) : (
              <EmptyState
                icon={ClockIcon}
                title="No replacements recorded"
                description="This nest has not been replaced since it was added."
              />
            )
          ) : (
            <ol className="space-y-3" aria-label="Nest replacements">
              {loaded.map(revision => (
                <RevisionEntry key={revision.id} revision={revision} onView={setPdf} />
              ))}
            </ol>
          )}
        </div>
      </Modal>
      {pdf && (
        <WorkOrderPdfPreviewModal
          key={`revision-pdf-${pdf.documentId}`}
          source="document"
          sourceId={pdf.documentId}
          title={pdf.title}
          fileName={pdf.fileName}
          onClose={() => setPdf(null)}
        />
      )}
    </>
  );
}
