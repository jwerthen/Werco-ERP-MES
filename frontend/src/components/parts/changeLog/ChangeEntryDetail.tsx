/**
 * One change-log entry, opened by `?entry=<id>` on Part Detail. It is read BY ID
 * (`GET /part-change-log/{id}`), never found in a filtered list, so a deep link always opens the
 * entry it names — and an unknown / other-company id renders ErrorState, not a blank modal.
 *
 * The footer offers only the verbs this person and this status allow (`recordWriteAccess`); the
 * server stays the authority, and each verb re-reads the server's entry (non-optimistic).
 *
 * PR 5c: the entry carries an office comment thread (`entity_type="part_change_entry"`). It is
 * mounted only once the entry itself has loaded, so a refused or unknown id never shows a thread;
 * the comment routes re-check the entry's tenancy and visibility on their own. A comment
 * notification links back here (`/parts/{id}?tab=changes&entry={id}`), never to the work order.
 */

import React, { useCallback, useEffect, useState } from 'react';
import { Modal, Button, ErrorState, StatusBadge } from '../../ui';
import api from '../../../services/api';
import type { PartChangeEntryDetail } from '../../../types/partChange';
import { toDisplayString } from '../../../utils/apiError';
import { formatCentralDateTime } from '../../../utils/centralTime';
import {
  PART_CHANGE_KIND_LABELS,
  PART_CHANGE_SCOPE_LABELS,
  changeAuthorLabel,
  changeEntryLabel,
  changeEntryTitle,
  changeItemLabel,
  formatChangeDate,
} from '../../../utils/partChangeLabels';
import { canDecidePartChange, canVerifyPartChange, partChangeVerifyConflict } from '../../../utils/recordWriteAccess';
import { ChangeEventHistory } from './ChangeEventHistory';
import { ChangeActionDialog, type ChangeAction } from './ChangeActionDialog';
import CommentsPanel from '../../comments/CommentsPanel';
import type { User } from '../../../types';

interface ChangeEntryDetailProps {
  entryId: number;
  user: User | null | undefined;
  onClose: () => void;
  /** After any verb succeeds, so the list and counts can re-read. */
  onChanged: () => void;
  /** Opens a linked document by id; omit to show the title as plain text. */
  onOpenDocument?: (documentId: number) => void;
  /**
   * Opens the entry's laser nest on a part's Nests tab (PR 6b). Offered only while the nest is
   * still live; omit to show the nest as plain text.
   */
  onOpenNest?: (entry: PartChangeEntryDetail) => void;
}

/** "CNC# 99001 · Rev B · WO-1001" for an entry's resolved nest link. */
export function changeNestLinkText(link: NonNullable<PartChangeEntryDetail['laser_nest_link']>): string {
  const revision = link.current_revision ?? link.revision_label;
  return [
    link.cnc_number ? `CNC# ${link.cnc_number}` : link.nest_label,
    revision ? `Rev ${revision}` : null,
    link.work_order_number,
  ]
    .filter(Boolean)
    .join(' · ');
}

export function availableChangeActions(entry: PartChangeEntryDetail, user: User | null | undefined): ChangeAction[] {
  const actions: ChangeAction[] = [];
  const decide = canDecidePartChange(user);
  // Status rules mirror part_change_service: verify only a `recorded` change (re-confirmation is
  // PR 7's verb); withdraw / supersede a recorded, verified or needs-re-confirmation one; respond on
  // any undecided-or-decided suggestion (a decision can be revisited); implemented until closed.
  if (entry.kind === 'engineering_change') {
    const retirable = ['recorded', 'verified', 'needs_reconfirmation'].includes(entry.status);
    if (entry.status === 'recorded' && canVerifyPartChange(user) && !partChangeVerifyConflict(user, entry)) {
      actions.push('verify');
    }
    if (decide && retirable) actions.push('withdraw');
    if (decide && retirable) actions.push('supersede');
  } else {
    if (decide && ['open', 'under_review', 'approved', 'rejected'].includes(entry.status)) actions.push('respond');
    if (decide && (entry.status === 'open' || entry.status === 'under_review' || entry.status === 'approved')) {
      actions.push('implemented');
    }
  }
  return actions;
}

const ACTION_LABELS: Record<ChangeAction, string> = {
  respond: 'Respond / decide',
  verify: 'Mark verified',
  implemented: 'Mark implemented',
  withdraw: 'Withdraw',
  supersede: 'Supersede',
};

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">{label}</dt>
      <dd className="mt-0.5 text-sm text-slate-200 [overflow-wrap:anywhere]">{children}</dd>
    </div>
  );
}

export function ChangeEntryDetail({
  entryId,
  user,
  onClose,
  onChanged,
  onOpenDocument,
  onOpenNest,
}: ChangeEntryDetailProps) {
  const [entry, setEntry] = useState<PartChangeEntryDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [action, setAction] = useState<ChangeAction | null>(null);

  useEffect(() => {
    let cancelled = false;
    setEntry(null);
    setError(null);
    api
      .getPartChangeEntry(entryId)
      .then(row => {
        if (!cancelled) setEntry(row);
      })
      .catch((err: any) => {
        if (!cancelled) {
          setError(
            err?.response?.status === 404
              ? 'This change-log entry does not exist or you cannot open it.'
              : toDisplayString(err?.response?.data?.detail) || 'Unable to load the change-log entry.'
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [entryId, attempt]);

  const retry = useCallback(() => setAttempt(n => n + 1), []);

  const verifyConflict =
    entry && entry.kind === 'engineering_change' && canVerifyPartChange(user)
      ? entry.status === 'recorded' && partChangeVerifyConflict(user, entry)
      : null;
  const actions = entry ? availableChangeActions(entry, user) : [];

  return (
    <Modal open onClose={onClose} size="3xl" ariaLabelledBy="change-entry-title">
      {error && (
        <>
          <h2 id="change-entry-title" className="text-lg font-semibold text-white">
            Change-log entry
          </h2>
          <ErrorState title="Could not open the entry" message={error} onRetry={retry} className="mt-3" />
          <div className="mt-3 flex justify-end">
            <Button variant="secondary" onClick={onClose}>
              Close
            </Button>
          </div>
        </>
      )}
      {!error && !entry && (
        <>
          <h2 id="change-entry-title" className="text-lg font-semibold text-white">
            Change-log entry
          </h2>
          <p className="mt-3 text-sm text-slate-400" role="status">
            Loading…
          </p>
        </>
      )}
      {entry && (
        <>
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0">
              <h2 id="change-entry-title" className="text-lg font-semibold text-white [overflow-wrap:anywhere]">
                <span className="tabular-nums text-slate-400">{entry.label}</span> {changeEntryTitle(entry)}
              </h2>
              <p className="mt-0.5 text-xs text-slate-400">
                {PART_CHANGE_KIND_LABELS[entry.kind]} · {changeItemLabel(entry)} · Rev{' '}
                <span className="tabular-nums">{entry.part_revision}</span>
                {entry.source === 'import' && ' · imported'}
                {entry.source === 'kiosk' && ' · from the kiosk'}
              </p>
            </div>
            <StatusBadge status={entry.status} />
          </div>

          <p className="mt-3 whitespace-pre-wrap border border-fd-line bg-fd-sunken px-3 py-2 text-sm text-slate-200 [overflow-wrap:anywhere]">
            {entry.description}
          </p>

          <dl className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3">
            <Field label="Recorded by">{changeAuthorLabel(entry)}</Field>
            <Field label="Date">{formatChangeDate(entry.occurred_on)}</Field>
            <Field label="Applies to">
              {PART_CHANGE_SCOPE_LABELS[entry.scope]}
              {entry.scope === 'this_unit_only' && entry.unit_number ? ` · unit ${entry.unit_number}` : ''}
            </Field>
            {(entry.work_order_number || (entry.unit_number && entry.scope !== 'this_unit_only')) && (
              <Field label="Work order / unit">
                {[entry.work_order_number, entry.unit_number ? `unit ${entry.unit_number}` : ''].filter(Boolean).join(' · ')}
              </Field>
            )}
            {entry.document_id && (
              <Field label="Document">
                {onOpenDocument ? (
                  <button
                    type="button"
                    className="text-left text-blue-300 underline-offset-2 hover:underline"
                    onClick={() => onOpenDocument(entry.document_id as number)}
                  >
                    {entry.document_title || `Document ${entry.document_id}`}
                  </button>
                ) : (
                  entry.document_title || `Document ${entry.document_id}`
                )}
              </Field>
            )}
            {entry.photo_document_id && (
              <Field label="Floor photo">
                {onOpenDocument ? (
                  <button
                    type="button"
                    className="text-left text-blue-300 underline-offset-2 hover:underline"
                    onClick={() => onOpenDocument(entry.photo_document_id as number)}
                  >
                    {entry.photo_document_title || `Photo ${entry.photo_document_id}`}
                  </button>
                ) : (
                  entry.photo_document_title || `Photo ${entry.photo_document_id}`
                )}
              </Field>
            )}
            {entry.laser_nest_link && (
              <Field label="Laser nest">
                {onOpenNest && entry.laser_nest_link.nest_exists && entry.laser_nest_link.laser_nest_id != null ? (
                  <button
                    type="button"
                    className="text-left text-blue-300 underline-offset-2 hover:underline"
                    onClick={() => onOpenNest(entry)}
                  >
                    {changeNestLinkText(entry.laser_nest_link)}
                  </button>
                ) : (
                  <span data-testid="change-entry-nest-text">
                    {changeNestLinkText(entry.laser_nest_link)}
                    {!entry.laser_nest_link.nest_exists && (
                      <span className="block text-xs text-slate-500">
                        The nest is no longer on a job
                        {entry.laser_nest_link.resolved_via === 'revision' ? ' (found through its revision)' : ''}
                      </span>
                    )}
                  </span>
                )}
              </Field>
            )}
            {entry.eco_number && <Field label="ECO">{entry.eco_number}</Field>}
            {entry.implemented_by_entry_id && (
              <Field label="Implemented by">{changeEntryLabel(entry.implemented_by_entry_id)}</Field>
            )}
            {entry.superseded_by_entry_id && (
              <Field label="Replaced by">{changeEntryLabel(entry.superseded_by_entry_id)}</Field>
            )}
            {entry.verified_by && (
              <Field label="Verified">
                {entry.verified_by_name || 'Unknown'}
                {entry.verified_at ? ` · ${formatCentralDateTime(entry.verified_at)}` : ''}
                {entry.verified_work_order_number ? ` · ${entry.verified_work_order_number}` : ''}
                {entry.verified_unit_number ? ` unit ${entry.verified_unit_number}` : ''}
              </Field>
            )}
            {entry.response_text && (
              <Field label="Latest response">
                {entry.response_text}
                {entry.response_by_name ? ` — ${entry.response_by_name}` : ''}
              </Field>
            )}
          </dl>

          <section className="mt-4 border-t border-fd-line pt-3" aria-labelledby="change-entry-history-title">
            <h3 id="change-entry-history-title" className="text-xs font-semibold uppercase tracking-wide text-slate-400">
              History
            </h3>
            <ChangeEventHistory events={entry.events} />
          </section>

          <CommentsPanel
            key={`comments-${entry.id}`}
            entityType="part_change_entry"
            entityId={entry.id}
            className="mt-4"
          />

          {verifyConflict && (
            <p className="mt-3 border border-fd-amber/30 bg-fd-amber/10 px-3 py-2 text-xs text-fd-amber">
              {verifyConflict}
            </p>
          )}

          <div className="mt-4 flex flex-wrap justify-end gap-2 border-t border-fd-line pt-3">
            {actions.map(name => (
              <Button
                key={name}
                size="sm"
                variant={name === 'withdraw' ? 'danger' : name === 'verify' ? 'primary' : 'secondary'}
                onClick={() => setAction(name)}
              >
                {ACTION_LABELS[name]}
              </Button>
            ))}
            <Button size="sm" variant="ghost" onClick={onClose}>
              Close
            </Button>
          </div>

          <ChangeActionDialog
            action={action}
            entry={entry}
            onClose={() => setAction(null)}
            onDone={saved => {
              setAction(null);
              setEntry(saved);
              onChanged();
            }}
          />
        </>
      )}
    </Modal>
  );
}

export default ChangeEntryDetail;
