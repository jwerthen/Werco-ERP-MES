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
 *
 * PR 10b: an all-units engineering change that is recorded / verified and is not itself a copy can
 * be carried to the other members of its same-as group (`CarryToSameAsDialog`). The button needs
 * the member's group, so the detail reads it (component first, else the part) only when every
 * other condition already holds. A copy shows "Carried from CL-x" (with a chip when the source was
 * withdrawn / superseded); a source lists its "Carried to" copies.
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
import { CarryToSameAsDialog } from './CarryToSameAsDialog';
import type { PartSameAsMember } from '../../../types/partSameAs';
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
  /**
   * Opens another change-log entry (PR 10b: a copy's source, or a source's copy) on the part it
   * belongs to. Omit to show the label as plain text.
   */
  onOpenEntry?: (partId: number, entryId: number) => void;
}

/**
 * PR 10b: whether the "Carry to same-as parts" action can apply, before the same-as read — an
 * all-units engineering change that is recorded or verified, is not itself a carried copy, and a
 * person who may record engineering changes. The server re-checks every rule (and the group).
 */
export function canCarryToSameAs(entry: PartChangeEntryDetail, user: User | null | undefined): boolean {
  return (
    entry.kind === 'engineering_change' &&
    entry.scope === 'all_units' &&
    (entry.status === 'recorded' || entry.status === 'verified') &&
    !entry.carried_from_entry_id &&
    !entry.carried_from &&
    canDecidePartChange(user)
  );
}

interface CarryGroup {
  memberPartId: number;
  members: PartSameAsMember[];
}

/** The source member is the component when it is grouped, else the part (the server's rule). */
async function readCarryGroup(componentPartId: number | null, partId: number): Promise<CarryGroup | null> {
  const candidates = componentPartId ? [componentPartId, partId] : [partId];
  for (const candidate of candidates) {
    const read = await api.getPartSameAs(candidate);
    if (read.group && read.group.members.length > 1) return { memberPartId: candidate, members: read.group.members };
    if (read.group) return null;
  }
  return null;
}

const RETIRED_SOURCE: Partial<Record<string, string>> = {
  withdrawn: 'Source withdrawn',
  superseded: 'Source superseded',
};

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

/** The statuses `POST /part-change-log/{id}/verify` accepts (PR 13 added `needs_reconfirmation`). */
function verifiableStatus(status: string): boolean {
  return status === 'recorded' || status === 'needs_reconfirmation';
}

export function availableChangeActions(entry: PartChangeEntryDetail, user: User | null | undefined): ChangeAction[] {
  const actions: ChangeAction[] = [];
  const decide = canDecidePartChange(user);
  // Status rules mirror part_change_service: verify a `recorded` change, or (PR 13) a
  // `needs_reconfirmation` one on a job of its old revision — the dialog's picker lists what the
  // server returns and a new-revision job answers 409, shown verbatim; withdraw / supersede a
  // recorded, verified or needs-re-confirmation one; respond on any undecided-or-decided
  // suggestion (a decision can be revisited); implemented until closed.
  if (entry.kind === 'engineering_change') {
    const retirable = ['recorded', 'verified', 'needs_reconfirmation'].includes(entry.status);
    if (verifiableStatus(entry.status) && canVerifyPartChange(user) && !partChangeVerifyConflict(user, entry)) {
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
  onOpenEntry,
}: ChangeEntryDetailProps) {
  const [entry, setEntry] = useState<PartChangeEntryDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [action, setAction] = useState<ChangeAction | null>(null);
  const [carryGroup, setCarryGroup] = useState<CarryGroup | null>(null);
  const [carryOpen, setCarryOpen] = useState(false);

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

  // PR 10b: the same-as group, read only when the carry action could otherwise apply.
  const carryEligible = !!entry && canCarryToSameAs(entry, user);
  const carryComponentId = entry?.component_part_id ?? null;
  const carryPartId = entry?.part_id ?? 0;
  useEffect(() => {
    setCarryGroup(null);
    if (!carryEligible || !carryPartId) return;
    let cancelled = false;
    readCarryGroup(carryComponentId, carryPartId)
      .then(group => {
        if (!cancelled) setCarryGroup(group);
      })
      .catch(() => {
        // The action stays hidden; the server would decide anyway.
        if (!cancelled) setCarryGroup(null);
      });
    return () => {
      cancelled = true;
    };
  }, [carryEligible, carryComponentId, carryPartId]);

  const entryLink = (partId: number, entryId: number, label: string) =>
    onOpenEntry ? (
      <button
        type="button"
        className="text-left tabular-nums text-blue-300 underline-offset-2 hover:underline"
        onClick={() => onOpenEntry(partId, entryId)}
      >
        {label}
      </button>
    ) : (
      <span className="tabular-nums">{label}</span>
    );

  const verifyConflict =
    entry && entry.kind === 'engineering_change' && canVerifyPartChange(user)
      ? verifiableStatus(entry.status) && partChangeVerifyConflict(user, entry)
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
                {[entry.work_order_number, entry.unit_number ? `unit ${entry.unit_number}` : '']
                  .filter(Boolean)
                  .join(' · ')}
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
            {(entry.carried_from || entry.carried_from_entry_id) && (
              <Field label="Carried from">
                <span data-testid="change-entry-carried-from">
                  {entry.carried_from
                    ? entryLink(entry.carried_from.part_id, entry.carried_from.entry_id, entry.carried_from.label)
                    : (entry.carried_from_label ?? changeEntryLabel(entry.carried_from_entry_id as number))}
                  {entry.carried_from?.part_number && (
                    <span className="text-slate-400">
                      {' '}
                      · {entry.carried_from.component_part_number ?? entry.carried_from.part_number}
                    </span>
                  )}
                  {entry.carried_from && RETIRED_SOURCE[entry.carried_from.status] && (
                    <span
                      data-testid="carried-source-retired-chip"
                      className="ml-1 rounded-sm border border-amber-500/60 px-1 text-[10px] font-semibold uppercase tracking-wide text-amber-300"
                    >
                      {RETIRED_SOURCE[entry.carried_from.status]}
                    </span>
                  )}
                </span>
              </Field>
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

          {entry.carried_to && entry.carried_to.length > 0 && (
            <section className="mt-4 border-t border-fd-line pt-3" aria-labelledby="change-entry-carried-to-title">
              <h3
                id="change-entry-carried-to-title"
                className="text-xs font-semibold uppercase tracking-wide text-slate-400"
              >
                Carried to
              </h3>
              <ul className="mt-1 space-y-1 text-sm text-slate-200" aria-labelledby="change-entry-carried-to-title">
                {entry.carried_to.map(copy => (
                  <li key={copy.entry_id} className="flex flex-wrap items-center gap-2">
                    {entryLink(copy.unit_part_id, copy.entry_id, copy.label)}
                    <span className="font-mono text-xs text-slate-300">
                      {copy.component_part_number ?? `Part ${copy.component_part_id}`}
                    </span>
                    <span className="text-xs text-slate-500">
                      on {copy.unit_part_number ?? `part ${copy.unit_part_id}`}
                    </span>
                    <StatusBadge status={copy.status} />
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section className="mt-4 border-t border-fd-line pt-3" aria-labelledby="change-entry-history-title">
            <h3
              id="change-entry-history-title"
              className="text-xs font-semibold uppercase tracking-wide text-slate-400"
            >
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
                {name === 'verify' && entry.status === 'needs_reconfirmation'
                  ? `Verify on a rev ${entry.part_revision} job`
                  : ACTION_LABELS[name]}
              </Button>
            ))}
            {carryEligible && carryGroup && (
              <Button size="sm" variant="secondary" onClick={() => setCarryOpen(true)}>
                Carry to same-as parts
              </Button>
            )}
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

          {carryGroup && (
            <CarryToSameAsDialog
              open={carryOpen}
              entry={entry}
              memberPartId={carryGroup.memberPartId}
              members={carryGroup.members}
              onClose={() => setCarryOpen(false)}
              onDone={result => {
                setCarryOpen(false);
                if (result.source) setEntry(result.source);
                else retry();
                onChanged();
              }}
            />
          )}
        </>
      )}
    </Modal>
  );
}

export default ChangeEntryDetail;
