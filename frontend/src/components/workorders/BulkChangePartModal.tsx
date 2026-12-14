/**
 * Change the part MANY work orders build — `POST /work-orders/bulk-change-part`.
 *
 * Two steps, because the real run is ALL-OR-NOTHING: one blocked work order
 * refuses the whole batch (409, nothing written). So:
 *
 *   1. "Check" runs the dry run (writes nothing) and lists every selected work
 *      order as eligible or blocked, with the server's blocker reasons and any
 *      per-row warnings.
 *   2. "Change N work orders" commits, enabled only when the check found no
 *      blocked work order. Otherwise the dialog says to deselect the blocked
 *      ones and offers "Deselect blocked", which drops them from the page's
 *      selection. The remaining rows were all eligible in the same check, so
 *      the check stays valid for them (the server re-checks under its locks
 *      anyway — the dry run is a preview, never authorization).
 *
 * Record correction (Admin only, `canCorrectRecordedWork`): a checkbox that
 * sends `correct_recorded_work: true` on the check and the commit. An Admin may
 * select IN_PROGRESS jobs, and those can only be corrected, so Check stays
 * disabled until the checkbox is ticked whenever one is selected.
 *
 * Changing the part, the rebuild choice or the correction flag, or adding a
 * work order to the selection, invalidates the check. A 409 on the real run whose detail carries
 * `results` (something changed between check and commit) is shown as the new
 * check.
 *
 * Server-GATED, so NON-optimistic: nothing on the list moves until the server
 * answers; the caller re-reads the list afterwards.
 */

import React, { useCallback, useEffect, useId, useMemo, useState } from 'react';
import api from '../../services/api';
import { Button, LoadingButton, Modal, useToast } from '../ui';
import {
  BULK_CHANGE_PART_MAX,
  ChangePartError,
  ChangePartFields,
  correctionFlag,
  PartChangeErrorPanel,
  PartChangeWarningList,
  parseChangePartError,
  uniqueWarnings,
  useChangePartCandidates,
} from './changePart';
import type { WorkOrderBulkChangePartResult, WorkOrderChangePartWarning } from '../../types';

export interface BulkChangePartTarget {
  id: number;
  work_order_number: string;
  part_number?: string | null;
  /** The job's status; any `in_progress` one requires a record correction. */
  status?: string;
}

export interface BulkChangePartModalProps {
  open: boolean;
  /** The selected work orders (draft / released rows of the loaded page). */
  workOrders: BulkChangePartTarget[];
  onClose: () => void;
  /** Drop these ids from the page's selection. */
  onDeselect: (ids: number[]) => void;
  /** Fired after a committed run; the caller clears the selection and re-reads the list. */
  onChanged: () => void;
  /** Admin only: offer the record-correction checkbox. Never true for a Manager. */
  canCorrectRecordedWork?: boolean;
}

interface CheckState {
  partId: string;
  rebuild: boolean;
  correct: boolean;
  /** Target-part warnings. */
  warnings: WorkOrderChangePartWarning[];
  results: WorkOrderBulkChangePartResult[];
}

const plural = (n: number) => `${n} work order${n === 1 ? '' : 's'}`;

export default function BulkChangePartModal({
  open,
  workOrders,
  onClose,
  onDeselect,
  onChanged,
  canCorrectRecordedWork = false,
}: BulkChangePartModalProps) {
  const { showToast } = useToast();
  const titleId = useId();
  const candidates = useChangePartCandidates(open);
  const [partId, setPartId] = useState('');
  const [reason, setReason] = useState('');
  const [rebuild, setRebuild] = useState(false);
  const [correct, setCorrect] = useState(false);
  const [check, setCheck] = useState<CheckState | null>(null);
  const [checking, setChecking] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<ChangePartError | null>(null);

  useEffect(() => {
    if (!open) return;
    setPartId('');
    setReason('');
    setRebuild(false);
    setCorrect(false);
    setCheck(null);
    setError(null);
  }, [open]);

  const targetIds = useMemo(() => workOrders.map(wo => wo.id), [workOrders]);
  const tooMany = targetIds.length > BULK_CHANGE_PART_MAX;
  const reasonBlank = reason.trim() === '';
  const busy = checking || submitting;
  const correcting = canCorrectRecordedWork && correct;
  const sendRebuild = rebuild && !correcting;
  const inProgressCount = useMemo(() => workOrders.filter(wo => wo.status === 'in_progress').length, [workOrders]);
  // An in-progress job can only be corrected; Check waits for the checkbox.
  const needsCorrection = inProgressCount > 0 && !correcting;

  // The check, narrowed to the CURRENT selection. Valid only while it was made
  // for this part + rebuild choice + correction flag and covers every selected id.
  const view = useMemo(() => {
    if (!check || check.partId !== partId || check.rebuild !== sendRebuild || check.correct !== correcting) return null;
    const byId = new Map(check.results.map(result => [result.work_order_id, result]));
    if (!targetIds.every(id => byId.has(id))) return null;
    const rows = targetIds.map(id => byId.get(id) as WorkOrderBulkChangePartResult);
    const blockedRows = rows.filter(row => !row.eligible || row.blockers.length > 0);
    return { rows, blockedRows, warnings: check.warnings };
  }, [check, partId, sendRebuild, correcting, targetIds]);

  const canCheck = !busy && !tooMany && !needsCorrection && targetIds.length > 0 && partId !== '' && !reasonBlank;
  const canCommit =
    !busy &&
    !tooMany &&
    !needsCorrection &&
    targetIds.length > 0 &&
    view !== null &&
    view.blockedRows.length === 0 &&
    !reasonBlank;

  const close = useCallback(() => {
    if (submitting) return;
    onClose();
  }, [submitting, onClose]);

  const runCheck = async () => {
    if (!canCheck) return;
    setChecking(true);
    setError(null);
    const checkedPart = partId;
    const checkedRebuild = sendRebuild;
    const checkedCorrect = correcting;
    try {
      const response = await api.bulkChangeWorkOrderPart({
        work_order_ids: targetIds,
        new_part_id: Number(checkedPart),
        reason: reason.trim(),
        rebuild_operations: checkedRebuild,
        dry_run: true,
        ...correctionFlag(checkedCorrect),
      });
      setCheck({
        partId: checkedPart,
        rebuild: checkedRebuild,
        correct: checkedCorrect,
        warnings: response.warnings,
        results: response.results,
      });
    } catch (err) {
      setCheck(null);
      setError(parseChangePartError(err, 'Could not check these work orders'));
    } finally {
      setChecking(false);
    }
  };

  const commit = async () => {
    if (!canCommit || !view) return;
    setSubmitting(true);
    setError(null);
    const committedPart = partId;
    const committedRebuild = sendRebuild;
    const committedCorrect = correcting;
    try {
      const response = await api.bulkChangeWorkOrderPart({
        work_order_ids: targetIds,
        new_part_id: Number(committedPart),
        reason: reason.trim(),
        rebuild_operations: committedRebuild,
        dry_run: false,
        ...correctionFlag(committedCorrect),
      });
      const warnings = uniqueWarnings(response.warnings, ...response.results.map(row => row.warnings));
      const message =
        `Changed ${plural(response.changed_count)} to ${response.new_part_number}.` +
        (committedRebuild ? ' Operations rebuilt from the new routing.' : '');
      if (warnings.length > 0) {
        showToast('warning', `${message} ${warnings.map(w => w.message).join(' ')}`);
      } else {
        showToast('success', message);
      }
      onChanged();
      onClose();
    } catch (err) {
      const parsed = parseChangePartError(err, 'Failed to change the part');
      if (parsed.results) {
        // Something changed between the check and the commit: the refusal's rows
        // become the new check, so the blocked ones are named and deselectable.
        setCheck({
          partId: committedPart,
          rebuild: committedRebuild,
          correct: committedCorrect,
          warnings: view.warnings,
          results: parsed.results,
        });
      }
      setError(parsed);
    } finally {
      setSubmitting(false);
    }
  };

  const rowWarnings = view ? uniqueWarnings(view.warnings) : [];

  return (
    <Modal
      open={open}
      onClose={close}
      size="xl"
      padded={false}
      scroll={false}
      closeOnBackdrop={!submitting}
      closeOnEscape={!submitting}
      ariaLabelledBy={titleId}
    >
      <div className="modal-header">
        <h3 id={titleId} className="text-lg font-semibold">
          Change part — {plural(targetIds.length)}
        </h3>
      </div>
      <div className="modal-body max-h-[70vh] space-y-4 overflow-y-auto">
        <p className="text-sm text-slate-400">
          Every selected work order is changed to build the new part, or none is. Check first to see which ones are
          eligible. Customer, PO, due date, notes and unit # are not changed.
        </p>
        {tooMany && (
          <p role="alert" className="text-sm text-fd-amber">
            Change at most {BULK_CHANGE_PART_MAX} work orders at a time — deselect some to continue.
          </p>
        )}

        <ChangePartFields
          candidates={candidates}
          partId={partId}
          onPartChange={setPartId}
          reason={reason}
          onReasonChange={setReason}
          rebuild={rebuild}
          onRebuildChange={setRebuild}
          disabled={busy}
          plural
          correction={canCorrectRecordedWork ? { checked: correcting, onChange: setCorrect } : undefined}
        />

        {canCorrectRecordedWork && inProgressCount > 0 && (
          <p
            className={`text-sm ${needsCorrection ? 'text-fd-amber' : 'text-slate-400'}`}
            data-testid="bulk-change-part-in-progress-note"
          >
            {plural(inProgressCount)} in progress — an in-progress job can only be corrected. Tick the correction box
            above to check.
          </p>
        )}

        <div>
          <LoadingButton
            size="sm"
            variant="secondary"
            loading={checking}
            loadingText="Checking…"
            disabled={!canCheck}
            onClick={runCheck}
          >
            Check
          </LoadingButton>
          {!view && !checking && (
            <span className="ml-3 text-xs text-slate-400">
              {needsCorrection
                ? 'Tick the correction box, pick a part and give a reason, then check.'
                : 'Pick a part and give a reason, then check.'}
            </span>
          )}
        </div>

        {error && <PartChangeErrorPanel error={error} testId="bulk-change-part-error" />}

        {view && (
          <div className="space-y-3" aria-live="polite">
            <p className="text-sm text-slate-300" data-testid="bulk-change-part-summary">
              {view.rows.length - view.blockedRows.length} eligible · {view.blockedRows.length} blocked
            </p>
            <PartChangeWarningList warnings={rowWarnings} testId="bulk-change-part-warnings" />
            <div className="overflow-x-auto rounded-sm border border-fd-line">
              <table className="table w-full text-sm" data-testid="bulk-change-part-results">
                <thead>
                  <tr>
                    <th className="px-3 py-2 text-left">Work order</th>
                    <th className="px-3 py-2 text-left">Current part</th>
                    <th className="px-3 py-2 text-left">Result</th>
                  </tr>
                </thead>
                <tbody>
                  {view.rows.map(row => {
                    const isBlocked = !row.eligible || row.blockers.length > 0;
                    const fallbackNumber = workOrders.find(wo => wo.id === row.work_order_id)?.work_order_number;
                    return (
                      <tr key={row.work_order_id} data-testid={`bulk-change-part-row-${row.work_order_id}`}>
                        <td className="px-3 py-2 font-mono whitespace-nowrap">
                          {row.work_order_number ?? fallbackNumber ?? `#${row.work_order_id}`}
                        </td>
                        <td className="px-3 py-2 font-mono whitespace-nowrap">{row.old_part_number ?? '—'}</td>
                        <td className="px-3 py-2">
                          {isBlocked ? (
                            <>
                              <span className="font-semibold text-red-300">Blocked</span>
                              <ul className="mt-0.5 list-disc pl-5 text-xs text-red-300">
                                {row.blockers.map(blocker => (
                                  <li key={blocker}>{blocker}</li>
                                ))}
                              </ul>
                            </>
                          ) : (
                            <span className="font-semibold text-emerald-300">Eligible</span>
                          )}
                          {row.warnings.length > 0 && (
                            <ul className="mt-0.5 list-disc pl-5 text-xs text-amber-200">
                              {row.warnings.map(warning => (
                                <li key={`${warning.code}|${warning.message}`}>{warning.message}</li>
                              ))}
                            </ul>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {view.blockedRows.length > 0 && (
              <div
                className="flex flex-wrap items-center gap-3 text-sm text-fd-amber"
                data-testid="bulk-change-part-blocked-note"
              >
                <span>
                  {plural(view.blockedRows.length)} cannot be changed. Nothing is changed while any is blocked —
                  deselect the blocked ones to continue.
                </span>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busy}
                  onClick={() => {
                    setError(null);
                    onDeselect(view.blockedRows.map(row => row.work_order_id));
                  }}
                >
                  Deselect blocked
                </Button>
              </div>
            )}
          </div>
        )}
      </div>
      <div className="modal-footer">
        <Button variant="secondary" onClick={close} disabled={submitting}>
          Cancel
        </Button>
        <LoadingButton loading={submitting} loadingText="Changing…" disabled={!canCommit} onClick={commit}>
          Change {plural(view ? view.rows.length : targetIds.length)}
        </LoadingButton>
      </div>
    </Modal>
  );
}
