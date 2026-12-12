/**
 * Pre-click disclosure for every revision bump (Unit Change Log PR 11).
 *
 * Every door that moves a part to a new revision — New revision, New customer revision (7b) and the
 * Record change component bump (4c) — sends the part's open all-units engineering changes back to
 * "needs re-confirmation" in the same transaction. Work orders still running on the old revision
 * keep the floor's badge, as "changed — verify (rev A job)" (PR 13), until the change is verified on
 * one of them; answering Still needed records a new change that puts the badge back on every running
 * job of the part, and Obsolete takes it off. The three dialogs say so BEFORE the click, with the count from `GET /parts/{id}/revision-carry-preview`
 * — the same server query the bump runs, so the client never re-derives which entries move.
 *
 * The preview is a snapshot, never authorization: the bump re-selects under its own locks, and the
 * dialogs report what the SERVER carried afterwards. A failed preview never blocks the bump; it
 * degrades to a sentence that still says what any open change will do.
 */

import React, { useEffect, useState } from 'react';
import api from '../../services/api';
import type { PartRevisionCarryPreview } from '../../types';
import { oldRevisionJobTag } from '../../utils/partChangeLabels';

const LABEL_LIMIT = 5;

export interface RevisionCarryPreviewState {
  preview: PartRevisionCarryPreview | null;
  error: boolean;
}

/**
 * Reads the carry preview for `partId` while `enabled`. Re-reads when `reloadKey` changes (e.g.
 * after a 409 told the dialog its view was stale). Starts blank on every enable, so a reopened
 * dialog never shows the previous part's count.
 */
export function useRevisionCarryPreview(
  partId: number | null | undefined,
  enabled: boolean,
  reloadKey: number = 0
): RevisionCarryPreviewState {
  const [preview, setPreview] = useState<PartRevisionCarryPreview | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    setPreview(null);
    setError(false);
    if (!enabled || !partId) return;
    let cancelled = false;
    api
      .getRevisionCarryPreview(partId)
      .then(data => {
        if (!cancelled) setPreview(data);
      })
      .catch(() => {
        if (!cancelled) setError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [partId, enabled, reloadKey]);

  return { preview, error };
}

/**
 * The post-save sentence for `count` carried changes (shared by the three doors' warning toasts):
 * "2 open changes need re-confirmation: answer them under Re-confirm changes on the Change Log tab."
 */
export function carriedChangesNote(count: number, partNumber?: string): string {
  const whose = partNumber ? `${partNumber} ` : '';
  const plural = count === 1 ? '' : 's';
  const verb = count === 1 ? 'needs' : 'need';
  const pronoun = count === 1 ? 'it' : 'them';
  return `${count} open ${whose}change${plural} ${verb} re-confirmation: answer ${pronoun} under Re-confirm changes on the Change Log tab.`;
}

interface RevisionCarryDisclosureProps {
  state: RevisionCarryPreviewState;
  partNumber: string;
  /** The label being typed, when there is one; shown as "at Rev X". */
  newRevision?: string;
  className?: string;
}

/** The disclosure line. Renders nothing while nothing would move. */
export function RevisionCarryDisclosure({ state, partNumber, newRevision, className }: RevisionCarryDisclosureProps) {
  const { preview, error } = state;
  const target = newRevision?.trim();
  const atRevision = target ? (
    <>
      {' '}
      at Rev <span className="tabular-nums">{target.toUpperCase()}</span>
    </>
  ) : null;
  // Neutral tag: each carried change keeps the revision it was RECORDED at, which need not be the
  // part's current label (PR 11 Q6 heal), so the floor chip may read a different revision.
  const oldTag = oldRevisionJobTag(null);
  const badgeSentence = (
    <>
      Work orders already running on the old revision keep a &ldquo;changed — verify ({oldTag})&rdquo; badge until the
      change is verified on one of them; answering Still needed puts the badge back on every running job.
    </>
  );

  if (error) {
    return (
      <p role="note" className={`text-xs text-slate-400 ${className ?? ''}`} data-testid="revision-carry-disclosure">
        Open engineering changes on {partNumber} could not be checked. Any open change for all units will move to
        &ldquo;needs re-confirmation&rdquo;{atRevision}. {badgeSentence}
      </p>
    );
  }
  if (!preview) {
    return (
      <p className={`text-xs text-slate-500 ${className ?? ''}`} data-testid="revision-carry-loading">
        Checking open engineering changes…
      </p>
    );
  }
  if (preview.count <= 0) return null;

  const labels = preview.labels ?? [];
  const shown = labels.slice(0, LABEL_LIMIT);
  const more = labels.length - shown.length;
  const count = preview.count;
  return (
    <p role="note" className={`text-xs text-fd-amber ${className ?? ''}`} data-testid="revision-carry-disclosure">
      <span className="tabular-nums">{count}</span> open engineering change{count === 1 ? '' : 's'} for all units on{' '}
      {partNumber}
      {shown.length > 0 && (
        <>
          {' '}
          (<span className="tabular-nums">{shown.join(', ')}</span>
          {more > 0 ? ` and ${more} more` : ''})
        </>
      )}{' '}
      will move to &ldquo;needs re-confirmation&rdquo;{atRevision}. {badgeSentence}
    </p>
  );
}

export default RevisionCarryDisclosure;
