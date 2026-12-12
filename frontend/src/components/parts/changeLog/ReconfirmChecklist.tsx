/**
 * The re-confirmation checklist (Unit Change Log PR 7b, D2) on Part Detail → Change Log.
 *
 * Every move of the part to a new revision (New revision, a new customer revision, or a Record
 * change component bump — PR 11) flags every open "all units" engineering change on the part
 * `needs_reconfirmation`. Engineering then answers each one:
 *
 * - **Still needed** — the server records a NEW entry at the part's current revision, linked from
 *   the old one (`superseded_by_entry_id`), its BOM line re-pointed by find #. The old revision's
 *   record stays true.
 * - **Obsolete** — the server withdraws the entry with the reason.
 *
 * PR 13 (owner decisions Q5/Q6, option C): while it waits, the change keeps its floor badge on jobs
 * of the OLD revision until it is verified on one of them. Each row says how many such
 * verifications there were since the revision change (`old_revision_verifications`, from the same
 * list read; absent on an older API, then the line is left out), and the decision dialog says what
 * the answer does to the floor: Still needed records a `recorded` change that puts the badge back
 * on every running job of the part; Obsolete takes it off every job.
 *
 * Both need a reason. Each decision is its own server-gated call (role or the Engineering grant,
 * expected-version CAS, never an API token), made through an InputDialog with `pending` — so the
 * row leaves the list only once the server has answered. Everyone else sees the list read-only.
 *
 * Activation of the new BOM does NOT wait for this list to be empty (owner decision 3): open items
 * stay visible here until they are answered.
 *
 * The banner count is the page's own part-wide status count (`count`), so the tab costs no extra
 * read while nothing waits. The checklist reads its rows only when opened, across every revision
 * (`status=needs_reconfirmation`, no revision filter): the entries sit at the OLD revision while
 * the tab's default filter is the part's current one.
 */

import React, { useCallback, useEffect, useState } from 'react';
import { ExclamationTriangleIcon } from '@heroicons/react/24/outline';
import { Button, ErrorState, InputDialog, Modal, useToast } from '../../ui';
import api from '../../../services/api';
import type { User } from '../../../types';
import type { PartChangeEntry, PartChangeReconfirmDecision } from '../../../types/partChange';
import { changeEntryTitle, changeItemLabel, oldRevisionJobTag } from '../../../utils/partChangeLabels';
import { canReconfirmPartChange } from '../../../utils/recordWriteAccess';
import { toDisplayString } from '../../../utils/apiError';

interface ReconfirmChecklistProps {
  part: { id: number; part_number: string; revision: string };
  /** Part-wide `needs_reconfirmation` count (the page's status counts). 0 hides the banner. */
  count: number;
  user: User | null | undefined;
  /** Bumped by the page / tab after a write elsewhere, to re-read. */
  reloadKey?: number;
  /** After each decision, so the tab and the page counts re-read. */
  onChanged?: () => void;
  onOpenEntry?: (entryId: number) => void;
}

const LIST_LIMIT = 200; // the server cap

/**
 * "Verified on 1 rev A job since the revision change." — or "Not yet verified on a rev A job since
 * the revision change." — or null when the server did not send the count.
 */
export function oldRevisionVerificationLine(
  entry: Pick<PartChangeEntry, 'old_revision_verifications' | 'part_revision'>
): string | null {
  const count = entry.old_revision_verifications;
  if (typeof count !== 'number' || !Number.isFinite(count)) return null;
  const tag = oldRevisionJobTag(entry.part_revision);
  if (count <= 0) return `Not yet verified on ${/^old/.test(tag) ? 'an' : 'a'} ${tag} since the revision change.`;
  return `Verified on ${count} ${tag}${count === 1 ? '' : 's'} since the revision change.`;
}

/** What each answer does to the floor badge (owner decisions Q5/Q6, option C). */
export function reconfirmDecisionMessage(
  decision: PartChangeReconfirmDecision,
  partRevision: string,
  entry: PartChangeEntry
): string {
  const tag = oldRevisionJobTag(entry.part_revision);
  const verified = oldRevisionVerificationLine(entry);
  const prefix = verified ? `${verified} ` : '';
  if (decision === 'still_needed') {
    return (
      `${prefix}Records this change again at Rev ${partRevision}, linked to the original. ` +
      'Answering still needed puts a \u201cchanged — verify\u201d badge back on every running job of this part.'
    );
  }
  return (
    `${prefix}Withdraws this change; it no longer applies at the new revision. ` +
    `Obsolete also removes the \u201cchanged — verify\u201d badge from any ${tag} still running.`
  );
}

const DECISION_LABELS: Record<PartChangeReconfirmDecision, string> = {
  still_needed: 'Still needed',
  obsolete: 'Obsolete',
};

export function ReconfirmChecklist({
  part,
  count,
  user,
  reloadKey = 0,
  onChanged,
  onOpenEntry,
}: ReconfirmChecklistProps) {
  const { showToast } = useToast();
  const [entries, setEntries] = useState<PartChangeEntry[] | null>(null);
  const [total, setTotal] = useState(0);
  const [loadError, setLoadError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [open, setOpen] = useState(false);
  const [decision, setDecision] = useState<{ entry: PartChangeEntry; decision: PartChangeReconfirmDecision } | null>(
    null
  );
  const [pending, setPending] = useState(false);
  const canDecide = canReconfirmPartChange(user);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoadError(false);
    api
      .getPartChangeLog(part.id, { status: ['needs_reconfirmation'], limit: LIST_LIMIT })
      .then(result => {
        if (cancelled) return;
        setEntries(result.items);
        setTotal(result.total);
      })
      .catch(() => {
        if (!cancelled) setLoadError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [open, part.id, reloadKey, attempt]);

  const submit = useCallback(
    async (reason: string) => {
      if (!decision || pending) return;
      setPending(true);
      try {
        await api.reconfirmPartChangeEntry(decision.entry.id, {
          expected_version: decision.entry.version,
          decision: decision.decision,
          reason,
        });
        showToast(
          'success',
          decision.decision === 'still_needed'
            ? `${decision.entry.label} carried to Rev ${part.revision}.`
            : `${decision.entry.label} marked obsolete.`
        );
        setDecision(null);
        setAttempt(n => n + 1);
        onChanged?.();
      } catch (err: any) {
        // Keep the reason dialog up: a stale version (409) or a refusal is the server's sentence.
        showToast('error', toDisplayString(err?.response?.data?.detail) || 'Could not record the decision.');
      } finally {
        setPending(false);
      }
    },
    [decision, pending, part.revision, showToast, onChanged]
  );

  if (count <= 0 && !open) return null;

  return (
    <>
      {count > 0 && (
        <div
          role="status"
          data-testid="reconfirm-banner"
          className="flex flex-wrap items-center gap-2 border border-fd-amber/40 bg-fd-amber/10 px-3 py-2 text-sm text-fd-amber"
        >
          <ExclamationTriangleIcon className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
          <span>
            {count} change{count === 1 ? '' : 's'} from an earlier revision need{count === 1 ? 's' : ''} re-confirmation
            for Rev <span className="tabular-nums">{part.revision}</span>.
          </span>
          <Button size="sm" variant="secondary" className="ml-auto" onClick={() => setOpen(true)}>
            Review ({count})
          </Button>
        </div>
      )}

      <Modal open={open} onClose={() => setOpen(false)} size="lg" ariaLabelledBy="reconfirm-title">
        <h2 id="reconfirm-title" className="text-lg font-semibold text-white">
          Re-confirm changes for Rev {part.revision}
        </h2>
        <p className="mt-1 text-sm text-slate-400">
          {canDecide
            ? 'For each change recorded against an earlier revision: Still needed records it again at the current revision; Obsolete withdraws it. Both need a reason.'
            : 'These changes are waiting for engineering to re-confirm them. Only engineering can answer them.'}
        </p>
        {loadError ? (
          <ErrorState
            className="mt-3"
            message="Unable to load the changes waiting for re-confirmation."
            onRetry={() => setAttempt(n => n + 1)}
          />
        ) : entries === null ? (
          <p className="mt-4 text-sm text-slate-500">Loading…</p>
        ) : entries.length === 0 ? (
          <p className="mt-4 text-sm text-slate-400" data-testid="reconfirm-empty">
            Nothing left to re-confirm.
          </p>
        ) : (
          <ul
            className="mt-3 max-h-[60vh] divide-y divide-fd-line overflow-y-auto border border-fd-line"
            data-testid="reconfirm-list"
          >
            {entries.map(entry => (
              <li
                key={entry.id}
                data-testid={`reconfirm-row-${entry.id}`}
                className="flex flex-wrap items-start gap-2 px-2 py-2 text-sm"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-baseline gap-2">
                    {onOpenEntry ? (
                      <button
                        type="button"
                        className="tabular-nums text-werco-navy-300 underline-offset-2 hover:underline"
                        onClick={() => onOpenEntry(entry.id)}
                      >
                        {entry.label}
                      </button>
                    ) : (
                      <span className="tabular-nums text-slate-300">{entry.label}</span>
                    )}
                    <span className="tabular-nums text-xs text-slate-500">Item {changeItemLabel(entry)}</span>
                    <span className="tabular-nums text-xs text-slate-500">Recorded at Rev {entry.part_revision}</span>
                  </div>
                  <p className="mt-0.5 text-slate-200 [overflow-wrap:anywhere]">{changeEntryTitle(entry)}</p>
                  {oldRevisionVerificationLine(entry) && (
                    <p data-testid={`reconfirm-old-jobs-${entry.id}`} className="mt-0.5 text-xs text-slate-400">
                      {oldRevisionVerificationLine(entry)}
                    </p>
                  )}
                </div>
                {canDecide && (
                  <div className="flex gap-1">
                    <Button size="sm" onClick={() => setDecision({ entry, decision: 'still_needed' })}>
                      Still needed
                    </Button>
                    <Button size="sm" variant="secondary" onClick={() => setDecision({ entry, decision: 'obsolete' })}>
                      Obsolete
                    </Button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
        {entries !== null && total > entries.length && (
          <p className="mt-2 text-xs text-slate-500">
            Showing the first {entries.length} of {total}. Answer these to see the rest.
          </p>
        )}
        <div className="mt-4 flex justify-end">
          <Button variant="secondary" onClick={() => setOpen(false)}>
            Close
          </Button>
        </div>
      </Modal>

      <InputDialog
        open={decision !== null}
        title={decision ? `${DECISION_LABELS[decision.decision]}: ${decision.entry.label}` : ''}
        message={decision ? reconfirmDecisionMessage(decision.decision, part.revision, decision.entry) : undefined}
        label="Reason"
        submitLabel={decision ? DECISION_LABELS[decision.decision] : 'Save'}
        pending={pending}
        onSubmit={value => void submit(value)}
        onCancel={() => setDecision(null)}
      />
    </>
  );
}

export default ReconfirmChecklist;
