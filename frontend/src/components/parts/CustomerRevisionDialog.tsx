/**
 * New customer revision (Unit Change Log PR 7b) — `POST /parts/{id}/customer-revision`.
 *
 * One server transaction does three things, and the dialog says all three before the click:
 * the part's revision moves through the audited revision door; the ACTIVE BOM's lines are copied
 * into a DRAFT, inactive BOM at the new label; and every open "all units" engineering change at
 * the part is flagged for re-confirmation. "This unit only" changes do not carry (owner decision 4).
 * The old BOM stays active until someone activates the new one.
 *
 * PR 11: the count of changes that will move comes from the server's carry preview (the same
 * query every bump door runs) and is shown before the click; the post-save toast is a `warning`
 * when the SERVER reports carried ids — the revision was made, but it left work for engineering.
 *
 * NON-OPTIMISTIC: server-gated (role, label already used → 409, token → 403). Nothing changes
 * locally before the response; a refusal keeps the dialog open with the typed values.
 */

import React, { useEffect, useState } from 'react';
import { Modal, FormField, Button, LoadingButton, useToast } from '../ui';
import api from '../../services/api';
import type { BOM, CustomerRevisionResult } from '../../types/engineering';
import { toDisplayString } from '../../utils/apiError';
import { RevisionCarryDisclosure, carriedChangesNote, useRevisionCarryPreview } from './RevisionCarryDisclosure';
import { deadComponentCopyNote } from '../../utils/deadComponent';

interface CustomerRevisionDialogProps {
  open: boolean;
  part: { id: number; part_number: string; revision: string };
  /** The part's active BOM — the one copied. The panel only opens this dialog when there is one. */
  activeBom: Pick<BOM, 'revision' | 'items'>;
  onClose: () => void;
  /** Receives the SERVER's result. */
  onCreated: (result: CustomerRevisionResult) => void;
}

export function CustomerRevisionDialog({ open, part, activeBom, onClose, onCreated }: CustomerRevisionDialogProps) {
  const { showToast } = useToast();
  const [newRevision, setNewRevision] = useState('');
  const [reason, setReason] = useState('');
  const [pending, setPending] = useState(false);
  // Re-read after a refused save: what the server would carry may have changed under the dialog.
  const [carryReload, setCarryReload] = useState(0);
  const carryPreview = useRevisionCarryPreview(part.id, open, carryReload);

  useEffect(() => {
    if (!open) return;
    setNewRevision('');
    setReason('');
  }, [open]);

  const trimmedRevision = newRevision.trim();
  const trimmedReason = reason.trim();
  const canSubmit = !!trimmedRevision && !!trimmedReason && !pending;
  const lineCount = activeBom.items.length;

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setPending(true);
    try {
      const result = await api.createCustomerRevision(part.id, {
        new_revision: trimmedRevision,
        reason: trimmedReason,
      });
      const carried = result.carried_forward_entry_ids?.length ?? 0;
      const revision = result.revision ?? result.part?.revision ?? trimmedRevision;
      const copied = result.copied_line_count ?? 0;
      const bomNote = ` A draft BOM at Rev ${revision} was copied with ${copied} line${copied === 1 ? '' : 's'}.`;
      const carriedNote = carried > 0 ? ` ${carriedChangesNote(carried)}` : '';
      // PR 12b: dead component lines on the new draft never refuse the copy; they turn the toast to
      // a warning, because release will refuse until they are replaced.
      const dead = deadComponentCopyNote(result.dead_component_lines);
      const deadNote = dead ? ` ${dead}` : '';
      showToast(
        carried > 0 || dead ? 'warning' : 'success',
        `${part.part_number} is now Rev ${revision}.${bomNote}${carriedNote}${deadNote}`
      );
      onCreated(result);
    } catch (err: any) {
      showToast('error', toDisplayString(err?.response?.data?.detail) || 'Could not record the customer revision.');
      setCarryReload(key => key + 1);
    } finally {
      setPending(false);
    }
  };

  const requestClose = () => {
    if (!pending) onClose();
  };

  return (
    <Modal open={open} onClose={requestClose} ariaLabelledBy="customer-revision-title">
      <h2 id="customer-revision-title" className="text-lg font-semibold text-white">
        New customer revision
      </h2>
      <div className="mt-1 space-y-1 text-sm text-slate-400">
        <p>
          {part.part_number} is currently Rev <span className="tabular-nums">{part.revision}</span>. Recording a new
          customer revision:
        </p>
        <ul className="list-disc space-y-0.5 pl-5" data-testid="customer-revision-effects">
          <li>records the new revision in the part&apos;s revision history with your reason;</li>
          <li>
            copies the active BOM (Rev <span className="tabular-nums">{activeBom.revision}</span>, {lineCount} line
            {lineCount === 1 ? '' : 's'}) into a <strong className="text-slate-200">draft</strong> BOM at the new
            revision. The current BOM stays active until the new one is released and activated;
          </li>
          <li>
            flags open engineering changes for all units for re-confirmation. Changes for one unit only do not carry
            forward.
          </li>
        </ul>
        <RevisionCarryDisclosure state={carryPreview} partNumber={part.part_number} newRevision={trimmedRevision} />
        <p>Work orders already created keep the BOM they were built from.</p>
      </div>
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
        <FormField label="Reason" required help="Why the customer revised the part, e.g. the drawing change notice.">
          {field => (
            <textarea {...field} className="input" rows={3} value={reason} onChange={e => setReason(e.target.value)} />
          )}
        </FormField>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" type="button" onClick={requestClose} disabled={pending}>
            Cancel
          </Button>
          <LoadingButton type="submit" loading={pending} disabled={!canSubmit}>
            Record customer revision
          </LoadingButton>
        </div>
      </form>
    </Modal>
  );
}

export default CustomerRevisionDialog;
