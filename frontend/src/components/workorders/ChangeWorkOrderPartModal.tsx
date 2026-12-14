/**
 * Change the part ONE work order builds — `POST /work-orders/{id}/change-part`.
 *
 * Preview, then commit. Picking a part (and flipping the rebuild checkbox) runs
 * the BULK route with `dry_run: true` and this one id: it writes nothing and
 * answers with this work order's blockers and warnings. Confirm then goes
 * through the single route with the work order's current `version`, so a job
 * someone else changed in the meantime is a 409, not a silent overwrite.
 *
 * The dry run needs a non-blank reason (the schema requires one), but the
 * person may not have typed it yet when they pick a part, so the PREVIEW sends
 * a fixed placeholder. Nothing is written on a dry run, so the placeholder is
 * never recorded; the real reason is required before Confirm enables and is
 * what the commit sends.
 *
 * Record correction (Admin only, `canCorrectRecordedWork`): a checkbox that
 * sends `correct_recorded_work: true` on BOTH the dry run and the commit and
 * re-runs the dry run when it flips. An IN_PROGRESS job can only be corrected,
 * so for one the checkbox starts checked and is locked on.
 *
 * Server-GATED, so NON-optimistic: nothing on the page changes until the server
 * answers, `pending` holds the dialog open, and a refusal stays on screen with
 * the server's own words (an ineligible work order's `{message, blockers}`
 * detail renders as a message and a list).
 */

import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import api from '../../services/api';
import { Button, LoadingButton, Modal, useToast } from '../ui';
import {
  ChangePartError,
  ChangePartFields,
  correctionFlag,
  PartChangeErrorPanel,
  PartChangeWarningList,
  parseChangePartError,
  partOptionLabel,
  uniqueWarnings,
  useChangePartCandidates,
} from './changePart';
import type { WorkOrderBulkChangePartResponse, WorkOrderChangePartResponse } from '../../types';

/** Sent as the dry run's reason only; a dry run records nothing. */
const PREVIEW_REASON = 'Preview only';

export interface ChangeWorkOrderPartSource {
  id: number;
  version: number;
  work_order_number: string;
  part_id: number | null;
  /** The job's status; an `in_progress` one can only take a record correction. */
  status?: string;
}

export interface ChangeWorkOrderPartModalProps {
  open: boolean;
  workOrder: ChangeWorkOrderPartSource | null;
  onClose: () => void;
  /** Fired after the server committed the change; the caller re-reads the work order. */
  onChanged: (result: WorkOrderChangePartResponse) => void;
  /** Admin only: offer the record-correction checkbox. Never true for a Manager. */
  canCorrectRecordedWork?: boolean;
}

type PreviewState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'ready'; response: WorkOrderBulkChangePartResponse }
  | { status: 'error'; error: ChangePartError };

export default function ChangeWorkOrderPartModal({
  open,
  workOrder,
  onClose,
  onChanged,
  canCorrectRecordedWork = false,
}: ChangeWorkOrderPartModalProps) {
  const { showToast } = useToast();
  const titleId = useId();
  const candidates = useChangePartCandidates(open);
  const [partId, setPartId] = useState('');
  const [reason, setReason] = useState('');
  const [rebuild, setRebuild] = useState(false);
  const [correct, setCorrect] = useState(false);
  const [preview, setPreview] = useState<PreviewState>({ status: 'idle' });
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<ChangePartError | null>(null);
  const previewSeq = useRef(0);

  const workOrderId = workOrder?.id ?? null;
  // An in-progress job can only be corrected: the checkbox is pre-checked and locked.
  const correctionLocked = canCorrectRecordedWork && workOrder?.status === 'in_progress';
  const correcting = canCorrectRecordedWork && (correct || correctionLocked);
  const sendRebuild = rebuild && !correcting;

  // Reset on every open.
  useEffect(() => {
    if (!open) return;
    setPartId('');
    setReason('');
    setRebuild(false);
    setCorrect(correctionLocked);
    setPreview({ status: 'idle' });
    setError(null);
  }, [open, workOrderId, correctionLocked]);

  // Dry run whenever the part, the rebuild choice or the correction flag changes. Reason is
  // deliberately NOT a dependency: it does not affect eligibility.
  useEffect(() => {
    if (!open || workOrderId == null || !partId) {
      // Drop any answer still in flight for a part that is no longer picked.
      previewSeq.current += 1;
      setPreview({ status: 'idle' });
      return;
    }
    const seq = previewSeq.current + 1;
    previewSeq.current = seq;
    setPreview({ status: 'loading' });
    setError(null);
    api
      .bulkChangeWorkOrderPart({
        work_order_ids: [workOrderId],
        new_part_id: Number(partId),
        reason: PREVIEW_REASON,
        rebuild_operations: sendRebuild,
        dry_run: true,
        ...correctionFlag(correcting),
      })
      .then(response => {
        if (seq === previewSeq.current) setPreview({ status: 'ready', response });
      })
      .catch((err: unknown) => {
        if (seq === previewSeq.current) {
          setPreview({ status: 'error', error: parseChangePartError(err, 'Could not check this change') });
        }
      });
  }, [open, workOrderId, partId, sendRebuild, correcting, previewAttempt]);

  const row = preview.status === 'ready' ? preview.response.results[0] : undefined;
  const blockers = row?.blockers ?? [];
  const warnings = preview.status === 'ready' ? uniqueWarnings(preview.response.warnings, row?.warnings ?? []) : [];
  const blocked = preview.status === 'ready' && (!row || !row.eligible || blockers.length > 0);
  const reasonBlank = reason.trim() === '';
  const canConfirm = !submitting && preview.status === 'ready' && !blocked && !reasonBlank;

  const close = useCallback(() => {
    if (submitting) return;
    onClose();
  }, [submitting, onClose]);

  const handleConfirm = async () => {
    if (!canConfirm || !workOrder) return;
    setSubmitting(true);
    setError(null);
    try {
      const result = await api.changeWorkOrderPart(workOrder.id, {
        version: workOrder.version,
        new_part_id: Number(partId),
        reason: reason.trim(),
        rebuild_operations: sendRebuild,
        ...correctionFlag(correcting),
      });
      const base =
        `${result.work_order.work_order_number ?? workOrder.work_order_number} now builds ${result.new_part_number}` +
        ` (was ${result.old_part_number}).` +
        (result.operations_rebuilt ? ' Operations rebuilt from the new routing.' : '');
      if (result.warnings.length > 0) {
        showToast('warning', `${base} ${result.warnings.map(w => w.message).join(' ')}`);
      } else {
        showToast('success', base);
      }
      onChanged(result);
      onClose();
    } catch (err) {
      setError(parseChangePartError(err, 'Failed to change the part'));
    } finally {
      setSubmitting(false);
    }
  };

  const currentPart = candidates.parts.find(part => part.id === workOrder?.part_id);

  return (
    <Modal
      open={open && workOrder !== null}
      onClose={close}
      size="lg"
      padded={false}
      scroll={false}
      closeOnBackdrop={!submitting}
      closeOnEscape={!submitting}
      ariaLabelledBy={titleId}
    >
      {workOrder && (
        <>
          <div className="modal-header">
            <h3 id={titleId} className="text-lg font-semibold">
              Change part — {workOrder.work_order_number}
            </h3>
          </div>
          <div className="modal-body max-h-[70vh] space-y-4 overflow-y-auto">
            <p className="text-sm text-slate-400">
              Currently builds{' '}
              <span className="font-mono text-slate-200">
                {currentPart
                  ? partOptionLabel(currentPart)
                  : workOrder.part_id != null
                    ? `part #${workOrder.part_id}`
                    : 'no part'}
              </span>
              . The BOM is re-pinned to the new part&apos;s active BOM. Customer, PO, due date, notes and unit # are not
              changed.
            </p>

            <ChangePartFields
              candidates={candidates}
              currentPartId={workOrder.part_id}
              partId={partId}
              onPartChange={setPartId}
              reason={reason}
              onReasonChange={setReason}
              rebuild={rebuild}
              onRebuildChange={setRebuild}
              disabled={submitting}
              correction={
                canCorrectRecordedWork
                  ? { checked: correcting, onChange: setCorrect, locked: correctionLocked }
                  : undefined
              }
            />

            <div aria-live="polite" className="space-y-3">
              {preview.status === 'loading' && (
                <p className="text-sm text-slate-400" data-testid="change-part-checking">
                  Checking this work order…
                </p>
              )}
              {preview.status === 'error' && (
                <div className="space-y-2">
                  <PartChangeErrorPanel error={preview.error} testId="change-part-preview-error" />
                  <Button size="sm" variant="secondary" onClick={() => setPreviewAttempt(n => n + 1)}>
                    Check again
                  </Button>
                </div>
              )}
              {preview.status === 'ready' && blocked && (
                <div
                  data-testid="change-part-blockers"
                  className="rounded-sm border border-red-500/60 bg-red-500/10 px-4 py-3 text-sm text-red-300"
                >
                  <p className="font-semibold">This work order&apos;s part cannot be changed:</p>
                  <ul className="mt-1 list-disc space-y-0.5 pl-5">
                    {blockers.map(blocker => (
                      <li key={blocker}>{blocker}</li>
                    ))}
                  </ul>
                </div>
              )}
              {preview.status === 'ready' && !blocked && (
                <p className="text-sm text-emerald-300" data-testid="change-part-eligible">
                  {correcting
                    ? 'Eligible as a record correction — recorded work stays as it is.'
                    : 'Eligible — no recorded work, material ties or stock movements block this change.'}
                </p>
              )}
              <PartChangeWarningList warnings={warnings} testId="change-part-warnings" />
            </div>

            {error && <PartChangeErrorPanel error={error} testId="change-part-error" />}
          </div>
          <div className="modal-footer">
            <Button variant="secondary" onClick={close} disabled={submitting}>
              Cancel
            </Button>
            <LoadingButton loading={submitting} loadingText="Changing…" disabled={!canConfirm} onClick={handleConfirm}>
              Confirm change
            </LoadingButton>
          </div>
        </>
      )}
    </Modal>
  );
}
