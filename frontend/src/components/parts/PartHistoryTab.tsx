import React, { useCallback } from 'react';
import api from '../../services/api';
import { PartHistoryCategory, TimelineQuery } from '../../types/jobPlanning';
import EntityTimelinePanel from '../timeline/EntityTimelinePanel';

const categories: readonly PartHistoryCategory[] = ['part', 'revision', 'bom', 'routing', 'document', 'change_log'];
const categoryLabels: Record<PartHistoryCategory, string> = {
  part: 'Part',
  revision: 'Revision',
  bom: 'BOM',
  routing: 'Routing',
  document: 'Document',
  change_log: 'Change log',
};

/**
 * Part History: who changed what, and when, on the part, its BOM, routings and the documents the
 * viewer can open, plus change-log events on entries that name the part. The server sends field
 * names only (never values, reasons or numbers); this renders exactly what it sends.
 */
export function PartHistoryTab({ partId }: { partId: number }) {
  const load = useCallback(
    (params: TimelineQuery<PartHistoryCategory>) => api.getPartHistory(partId, params),
    [partId]
  );
  return (
    <EntityTimelinePanel
      entityKey={partId}
      load={load}
      categories={categories}
      categoryLabels={categoryLabels}
      paramPrefix="history"
      sectionId="part-history"
      coverageFallback="Audited changes to this part, its BOM, routings and the documents you can open, and change-log events that name it. Field names only; values are not shown."
      className="card p-4"
    />
  );
}
