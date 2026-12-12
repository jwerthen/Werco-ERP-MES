/**
 * Copy BOM to the part's revision (Unit Change Log PR 9) — `POST /parts/{id}/bom-revision-copy`.
 *
 * The part has moved to a new revision (through New revision, a 4c component bump, or before PR 9)
 * but its BOM is still at the old one. This copies the ACTIVE BOM's lines into a DRAFT, inactive
 * BOM at the part's CURRENT recorded revision — nothing else: no revision bump, no carry-forward, no
 * work order touched. The dialog names both labels so a backwards-looking copy is seen before the
 * click.
 *
 * NON-OPTIMISTIC: server-gated (role, token → 403; a stale revision, a changed active BOM or a label
 * that already has a BOM, a deleted one included → 409; a failed audit → 503). It sends what the
 * person saw — `expected_revision` and `source_bom_id` — so the server refuses rather than copy a
 * source or to a label nobody confirmed. A refusal keeps the dialog open and is shown verbatim.
 */

import React, { useEffect, useState } from 'react';
import { Modal, FormField, Button, LoadingButton, useToast } from '../ui';
import api from '../../services/api';
import type { BOM, BOMRevisionCopyResult } from '../../types/engineering';
import { toDisplayString } from '../../utils/apiError';
import { BOM_COPY_REASON_MAX_LENGTH } from '../../utils/revisionLabel';
import { deadComponentCopyNote } from '../../utils/deadComponent';

interface BOMRevisionCopyDialogProps {
  open: boolean;
  part: { id: number; part_number: string; revision: string };
  /** The part's active BOM — the one copied. */
  activeBom: Pick<BOM, 'id' | 'revision' | 'items'>;
  onClose: () => void;
  /** Receives the SERVER's result. */
  onCopied: (result: BOMRevisionCopyResult) => void;
}

export function BOMRevisionCopyDialog({ open, part, activeBom, onClose, onCopied }: BOMRevisionCopyDialogProps) {
  const { showToast } = useToast();
  const [reason, setReason] = useState('');
  const [pending, setPending] = useState(false);

  useEffect(() => {
    if (open) setReason('');
  }, [open]);

  const targetRevision = part.revision.trim().toUpperCase();
  const sourceRevision = activeBom.revision;
  const lineCount = activeBom.items?.length ?? 0;
  const trimmedReason = reason.trim();
  const canSubmit = !!trimmedReason && !pending;

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setPending(true);
    try {
      const result = await api.copyBomToCurrentRevision(part.id, {
        reason: trimmedReason,
        expected_revision: part.revision,
        source_bom_id: activeBom.id,
      });
      const copied = result.copied_line_count ?? 0;
      // PR 12b: the copy is never refused for dead component lines; the server lists them and the
      // toast turns to a warning so they are replaced before the new draft is released.
      const deadNote = deadComponentCopyNote(result.dead_component_lines);
      showToast(
        deadNote ? 'warning' : 'success',
        `Draft BOM Rev ${result.revision ?? targetRevision} created for ${part.part_number} with ${copied} line` +
          `${copied === 1 ? '' : 's'}. Rev ${result.source_bom_revision ?? sourceRevision} stays active.` +
          (deadNote ? ` ${deadNote}` : '')
      );
      onCopied(result);
    } catch (err: any) {
      showToast('error', toDisplayString(err?.response?.data?.detail) || 'Could not copy the BOM.');
    } finally {
      setPending(false);
    }
  };

  const requestClose = () => {
    if (!pending) onClose();
  };

  return (
    <Modal open={open} onClose={requestClose} ariaLabelledBy="bom-revision-copy-title">
      <h2 id="bom-revision-copy-title" className="text-lg font-semibold text-white">
        Copy BOM Rev {sourceRevision} to Rev {targetRevision}
      </h2>
      <div className="mt-1 space-y-1 text-sm text-slate-400">
        <p>
          {part.part_number} is at Rev <span className="tabular-nums">{targetRevision}</span>, but its active BOM is Rev{' '}
          <span className="tabular-nums">{sourceRevision}</span>.
        </p>
        <ul className="list-disc space-y-0.5 pl-5" data-testid="bom-revision-copy-effects">
          <li>
            Copies {lineCount} line{lineCount === 1 ? '' : 's'} from Rev {sourceRevision} into a new{' '}
            <strong className="text-slate-200">draft</strong> BOM at Rev {targetRevision}.
          </li>
          <li>Rev {sourceRevision} stays active. Work orders are not changed.</li>
          <li>Release and activate Rev {targetRevision} when it is ready.</li>
        </ul>
      </div>
      <form onSubmit={handleSubmit} className="mt-4 space-y-3">
        <FormField label="Reason" required help="Why the BOM is copied, e.g. the drawing change behind the revision.">
          {field => (
            <textarea
              {...field}
              className="input"
              rows={3}
              maxLength={BOM_COPY_REASON_MAX_LENGTH}
              value={reason}
              onChange={e => setReason(e.target.value)}
            />
          )}
        </FormField>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" type="button" onClick={requestClose} disabled={pending}>
            Cancel
          </Button>
          <LoadingButton type="submit" loading={pending} disabled={!canSubmit}>
            Copy BOM
          </LoadingButton>
        </div>
      </form>
    </Modal>
  );
}

export default BOMRevisionCopyDialog;
