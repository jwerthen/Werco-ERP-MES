/**
 * A part's revision history (`GET /parts/{id}/revisions`, newest first) — one list shared by the
 * New revision dialog and the Part Detail Revisions tab.
 *
 * Linked records are shown BY ID ONLY. A source drawing is "Drawing #<id>", opened through
 * `onOpenDocument` (Part Detail sets `?document=<id>` and mounts DocumentDetail, whose own 404
 * says "Document not available" for one the viewer cannot see). Nothing here fetches a document
 * title to decorate the link: that read would disclose an export-controlled document's title to
 * someone who may not open it. An ECO is "ECO #<id>" as plain text — the Engineering Changes page
 * has no per-ECO deep link, and a link that lands on an unselected list would be worse than none.
 */

import React from 'react';
import { PartRevisionHistoryEntry } from '../../types';
import { formatCentralDate } from '../../utils/centralTime';

interface PartRevisionHistoryListProps {
  /** null = still loading. */
  history: PartRevisionHistoryEntry[] | null;
  error: boolean;
  /** When given, a source drawing renders as a button that opens it by id. */
  onOpenDocument?: (documentId: number) => void;
  /** Extra classes for the list (the dialog caps its height; the tab does not). */
  listClassName?: string;
}

export function PartRevisionHistoryList({
  history,
  error,
  onOpenDocument,
  listClassName = '',
}: PartRevisionHistoryListProps) {
  if (error) return <p className="mt-2 text-xs text-slate-500">Revision history could not be loaded.</p>;
  if (history === null) return <p className="mt-2 text-xs text-slate-500">Loading…</p>;
  if (history.length === 0) return <p className="mt-2 text-xs text-slate-500">No revision changes recorded yet.</p>;
  return (
    <ul className={`mt-2 divide-y divide-fd-line text-xs ${listClassName}`.trim()}>
      {history.map(entry => (
        <li key={entry.id} className="py-1.5">
          <div className="flex flex-wrap items-baseline gap-x-2 text-slate-300">
            <span className="font-semibold tabular-nums text-white">Rev {entry.revision}</span>
            {entry.previous_revision && (
              <span className="tabular-nums text-slate-500">from {entry.previous_revision}</span>
            )}
            <span className="text-slate-500">{formatCentralDate(entry.effective_at)}</span>
            {entry.created_by_name && <span className="text-slate-500">by {entry.created_by_name}</span>}
            {entry.source_document_id ? (
              onOpenDocument ? (
                <button
                  type="button"
                  className="tabular-nums text-blue-300 underline-offset-2 hover:underline"
                  onClick={() => onOpenDocument(entry.source_document_id as number)}
                >
                  Drawing #{entry.source_document_id}
                </button>
              ) : (
                <span className="tabular-nums text-slate-400">Drawing #{entry.source_document_id}</span>
              )
            ) : null}
            {entry.eco_id ? <span className="tabular-nums text-slate-400">ECO #{entry.eco_id}</span> : null}
          </div>
          <p className="text-slate-400">{entry.reason}</p>
        </li>
      ))}
    </ul>
  );
}

export default PartRevisionHistoryList;
