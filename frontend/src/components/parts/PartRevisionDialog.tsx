/**
 * New revision for a part — the UI for the one audited revision door,
 * `POST /parts/{id}/revision` (ADMIN/MANAGER, `parts:revise`).
 *
 * NON-OPTIMISTIC (CLAUDE.md convention): this is server-GATED — a same-value or
 * already-used label is 409, a missing reason or bad label 422 — so nothing is
 * changed locally before the response. On a refusal the server's `detail` is shown
 * as an error toast and the dialog stays open with the typed values intact; on
 * success the caller receives the SERVER's part and closes the dialog via `open`.
 *
 * PR 11: the bump also sends the part's open all-units engineering changes back to "needs
 * re-confirmation". The dialog says so before the click (`RevisionCarryDisclosure`, the server's
 * preview count) and, when the SERVER reports carried ids, the post-save toast is a `warning`.
 *
 * The compact history list reads `GET /parts/{id}/revisions` (newest first). It is a
 * pure read and degrades to a one-line notice if it fails, so a history read error
 * never blocks recording a revision.
 */

import React, { useEffect, useState } from 'react';
import { Modal, FormField, Button, LoadingButton, useToast } from '../ui';
import api from '../../services/api';
import { Part, PartRevisionHistoryEntry } from '../../types';
import { toDisplayString } from '../../utils/apiError';
import { PartRevisionHistoryList } from './PartRevisionHistoryList';
import { RevisionCarryDisclosure, carriedChangesNote, useRevisionCarryPreview } from './RevisionCarryDisclosure';

interface PartRevisionDialogProps {
  open: boolean;
  part: Part;
  onClose: () => void;
  /** Receives the SERVER's part — never a locally patched copy. */
  onRevised: (part: Part) => void;
}

export function PartRevisionDialog({ open, part, onClose, onRevised }: PartRevisionDialogProps) {
  const { showToast } = useToast();
  const [newRevision, setNewRevision] = useState('');
  const [reason, setReason] = useState('');
  const [pending, setPending] = useState(false);
  const [history, setHistory] = useState<PartRevisionHistoryEntry[] | null>(null);
  const [historyError, setHistoryError] = useState(false);
  // Re-read after a refused save: what the server would carry may have changed under the dialog.
  const [carryReload, setCarryReload] = useState(0);
  const carryPreview = useRevisionCarryPreview(part.id, open, carryReload);

  useEffect(() => {
    if (!open) return;
    setNewRevision('');
    setReason('');
    setHistory(null);
    setHistoryError(false);
    let cancelled = false;
    api
      .getPartRevisions(part.id)
      .then(rows => {
        if (!cancelled) setHistory(rows);
      })
      .catch(() => {
        if (!cancelled) setHistoryError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [open, part.id]);

  const trimmedRevision = newRevision.trim();
  const trimmedReason = reason.trim();
  const canSubmit = !!trimmedRevision && !!trimmedReason && !pending;

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setPending(true);
    try {
      const updated = await api.bumpPartRevision(part.id, { new_revision: trimmedRevision, reason: trimmedReason });
      // What the SERVER carried decides the toast, never the pre-click preview.
      const carried = updated.carried_forward_entry_ids?.length ?? 0;
      if (carried > 0) {
        showToast('warning', `${part.part_number} is now Rev ${updated.revision}. ${carriedChangesNote(carried)}`);
      } else {
        showToast('success', `${part.part_number} is now Rev ${updated.revision}`);
      }
      onRevised(updated);
    } catch (err: any) {
      showToast('error', toDisplayString(err?.response?.data?.detail) || 'Could not change the revision.');
      setCarryReload(key => key + 1);
    } finally {
      setPending(false);
    }
  };

  const requestClose = () => {
    if (!pending) onClose();
  };

  return (
    <Modal open={open} onClose={requestClose} ariaLabelledBy="part-revision-title">
      <h2 id="part-revision-title" className="text-lg font-semibold text-white">
        New revision
      </h2>
      <p className="mt-1 text-sm text-slate-400">
        {part.part_number} is currently Rev <span className="tabular-nums">{part.revision}</span>. The change is
        recorded in the part&apos;s revision history with your reason.
      </p>
      <form onSubmit={handleSubmit} className="mt-4 space-y-3">
        <FormField label="New revision" required help="1 to 5 letters or digits, not used before on this part.">
          {field => (
            <input
              {...field}
              className="input tabular-nums"
              maxLength={5}
              value={newRevision}
              onChange={e => setNewRevision(e.target.value)}
              autoComplete="off"
            />
          )}
        </FormField>
        <FormField label="Reason" required help="Why the revision changed, e.g. the customer drawing change notice.">
          {field => (
            <textarea {...field} className="input" rows={3} value={reason} onChange={e => setReason(e.target.value)} />
          )}
        </FormField>
        <RevisionCarryDisclosure state={carryPreview} partNumber={part.part_number} newRevision={trimmedRevision} />
        <div className="flex justify-end gap-2">
          <Button variant="secondary" type="button" onClick={requestClose} disabled={pending}>
            Cancel
          </Button>
          <LoadingButton type="submit" loading={pending} disabled={!canSubmit}>
            Record revision
          </LoadingButton>
        </div>
      </form>

      <section className="mt-5 border-t border-fd-line pt-3" aria-labelledby="part-revision-history-title">
        <h3 id="part-revision-history-title" className="text-xs font-semibold uppercase tracking-wide text-slate-400">
          Revision history
        </h3>
        <PartRevisionHistoryList history={history} error={historyError} listClassName="max-h-48 overflow-y-auto" />
      </section>
    </Modal>
  );
}
