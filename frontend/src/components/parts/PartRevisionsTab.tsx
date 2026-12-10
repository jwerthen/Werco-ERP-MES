/**
 * Part Detail → Revisions: the part's revision history (`GET /parts/{id}/revisions`), rendered by
 * the same PartRevisionHistoryList the New revision dialog uses. Recording a revision stays the
 * header's "New revision" action (its own gate); this tab only reads.
 */

import React, { useEffect, useState } from 'react';
import api from '../../services/api';
import { PartRevisionHistoryEntry } from '../../types';
import { PartRevisionHistoryList } from './PartRevisionHistoryList';

interface PartRevisionsTabProps {
  partId: number;
  /** Bumped by the page after a revision is recorded, to re-read the list. */
  reloadKey?: number;
  /** Opens a source drawing by id; omit to render the id as plain text. */
  onOpenDocument?: (documentId: number) => void;
}

export function PartRevisionsTab({ partId, reloadKey = 0, onOpenDocument }: PartRevisionsTabProps) {
  const [history, setHistory] = useState<PartRevisionHistoryEntry[] | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setHistory(null);
    setError(false);
    api
      .getPartRevisions(partId)
      .then(rows => {
        if (!cancelled) setHistory(rows);
      })
      .catch(() => {
        if (!cancelled) setError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [partId, reloadKey]);

  return (
    <section aria-labelledby="part-revisions-title" className="border border-fd-line bg-fd-panel p-3">
      <h2 id="part-revisions-title" className="text-xs font-semibold uppercase tracking-wide text-slate-400">
        Revision history
      </h2>
      <PartRevisionHistoryList history={history} error={error} onOpenDocument={onOpenDocument} />
    </section>
  );
}

export default PartRevisionsTab;
