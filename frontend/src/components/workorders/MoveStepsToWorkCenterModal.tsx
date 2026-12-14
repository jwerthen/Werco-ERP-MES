import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { Modal } from '../ui/Modal';
import { FormField } from '../ui/FormField';
import { Button } from '../ui/Button';
import { LoadingButton } from '../ui/LoadingButton';
import { useToast } from '../ui/Toast';
import api from '../../services/api';
import { apiErrorDetail } from '../../utils/apiError';
import { formatOperationLabel } from '../../utils/operationLabel';
import { isOperationVersionConflict, operationMoveBlocker } from '../../utils/routingChange';
import type { WorkCenter, WorkOrder, WorkOrderOperation } from '../../types';

interface MoveStepsToWorkCenterModalProps {
  open: boolean;
  workOrder: WorkOrder;
  /** The work order's live steps, by sequence. */
  operations: WorkOrderOperation[];
  onClose: () => void;
  /** Re-read the work order (after a move the server accepted, or a stale-version refusal). */
  onChanged: () => Promise<void> | void;
}

const FIELD = 'input w-full';
const label = (op: WorkOrderOperation) => formatOperationLabel(op.operation_number, op.sequence);
const versionsOf = (ops: WorkOrderOperation[]) => new Map(ops.map(op => [op.id, op.version]));

/**
 * Move several of a work order's steps to one work center in a single action — e.g. send every
 * remaining step of a weld unit from Fit-Up #1 to Fit-Up #2 — instead of editing each step.
 *
 * Server-GATED and NON-optimistic (`POST /work-orders/{id}/operations/move-work-center`, all or
 * nothing): nothing on screen moves until the server accepted and the work order was re-read,
 * and a refusal is shown verbatim with the dialog left open. Every step that can move starts
 * ticked; finished, skipped and running steps are listed but cannot be ticked.
 *
 * The versions sent are the ones the person saw when the dialog opened. They are replaced only
 * after a stale-version refusal (the server's text asks for a refresh and retry), never by a
 * background poll — otherwise the optimistic lock would stop protecting them.
 */
export default function MoveStepsToWorkCenterModal({
  open,
  workOrder,
  operations,
  onClose,
  onChanged,
}: MoveStepsToWorkCenterModalProps) {
  const { showToast } = useToast();
  const titleId = useId();
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  const [workCentersFailed, setWorkCentersFailed] = useState(false);
  const [targetId, setTargetId] = useState<number | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [note, setNote] = useState('');
  const [pending, setPending] = useState(false);
  const [versions, setVersions] = useState<Map<number, number>>(() => versionsOf(operations));

  const latestOperations = useRef(operations);
  latestOperations.current = operations;
  const [refreshSettled, setRefreshSettled] = useState(0);
  useEffect(() => {
    if (refreshSettled > 0) setVersions(versionsOf(latestOperations.current));
  }, [refreshSettled]);

  // Fresh state each time the dialog opens: every movable step ticked, versions as seen now.
  // A partly run (in_progress) step is movable but starts UNticked: the move is all-or-nothing
  // and only the server knows whether someone is clocked in to it, so pre-ticking it could sink
  // the whole batch. A person ticks it deliberately.
  useEffect(() => {
    if (!open) return;
    const current = latestOperations.current;
    setVersions(versionsOf(current));
    setSelected(
      new Set(current.filter(op => operationMoveBlocker(op) === null && op.status !== 'in_progress').map(op => op.id))
    );
    setTargetId(null);
    setNote('');
  }, [open]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setWorkCentersFailed(false);
    api
      .getWorkCenters(true)
      .then(centers => {
        if (!cancelled) setWorkCenters((centers ?? []).filter(wc => wc.is_active));
      })
      .catch(() => {
        if (!cancelled) {
          setWorkCenters([]);
          setWorkCentersFailed(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  const target = useMemo(() => workCenters.find(wc => wc.id === targetId) ?? null, [workCenters, targetId]);

  const rows = useMemo(
    () =>
      operations.map(op => {
        const blocker = operationMoveBlocker(op);
        const alreadyThere = targetId !== null && op.work_center_id === targetId;
        return { op, blocker, alreadyThere, movable: blocker === null && !alreadyThere };
      }),
    [operations, targetId]
  );
  const toMove = rows.filter(row => row.movable && selected.has(row.op.id)).map(row => row.op);
  const movableIds = rows.filter(row => row.movable).map(row => row.op.id);
  const allMovableSelected = movableIds.length > 0 && movableIds.every(id => selected.has(id));

  const toggle = (id: number) =>
    setSelected(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const toggleAll = () =>
    setSelected(prev => {
      const next = new Set(prev);
      if (allMovableSelected) movableIds.forEach(id => next.delete(id));
      else movableIds.forEach(id => next.add(id));
      return next;
    });

  const submit = async () => {
    if (pending || !target || toMove.length === 0) return;
    setPending(true);
    try {
      const result = await api.moveOperationsToWorkCenter(workOrder.id, {
        work_center_id: target.id,
        operations: toMove.map(op => ({ id: op.id, version: versions.get(op.id) ?? op.version })),
        ...(note.trim() ? { reason: note.trim() } : {}),
      });
      await onChanged();
      const moved = result.moved_operation_ids.length;
      showToast('success', `Moved ${moved} step${moved === 1 ? '' : 's'} to ${target.name}`);
      onClose();
    } catch (err) {
      showToast('error', apiErrorDetail(err, 'The steps were not moved'));
      if (isOperationVersionConflict(err)) {
        try {
          await onChanged();
        } catch {
          // The refresh failed; the versions below are re-read from whatever the page holds.
        }
        setRefreshSettled(n => n + 1);
      }
    } finally {
      setPending(false);
    }
  };

  const close = () => {
    if (!pending) onClose();
  };

  return (
    <Modal
      open={open}
      onClose={close}
      size="lg"
      ariaLabelledBy={titleId}
      closeOnBackdrop={!pending}
      closeOnEscape={!pending}
    >
      <h2 id={titleId} className="text-lg font-semibold text-fd-ink">
        Move steps to another work center
      </h2>
      <p className="mt-1 text-sm text-fd-mute">
        {workOrder.work_order_number}: every ticked step moves to the work center you pick, in one change. Finished,
        skipped and running steps stay where they are.
      </p>

      <div className="mt-4 space-y-4">
        <FormField label="Move to" required error={workCentersFailed ? 'Work centers could not be loaded' : null}>
          {field => (
            <select
              {...field}
              className={FIELD}
              value={targetId ?? ''}
              onChange={e => setTargetId(e.target.value ? Number(e.target.value) : null)}
              disabled={pending}
            >
              <option value="">Select a work center</option>
              {workCenters.map(wc => (
                <option key={wc.id} value={wc.id}>
                  {wc.code ? `${wc.code} — ${wc.name}` : wc.name}
                </option>
              ))}
            </select>
          )}
        </FormField>

        <fieldset>
          <div className="mb-1 flex items-center justify-between">
            <legend className="text-sm font-medium text-fd-ink">Steps</legend>
            <button
              type="button"
              className="text-xs font-medium text-fd-blue hover:underline disabled:opacity-40"
              onClick={toggleAll}
              disabled={pending || movableIds.length === 0}
            >
              {allMovableSelected ? 'Clear all' : 'Select all'}
            </button>
          </div>
          <ul className="divide-y divide-fd-line rounded-sm border border-fd-line bg-fd-panel">
            {rows.map(({ op, blocker, alreadyThere, movable }) => {
              const checkboxId = `move-step-${op.id}`;
              return (
                <li key={op.id} className="flex items-center gap-3 px-3 py-2" data-testid={`move-step-row-${op.id}`}>
                  <input
                    id={checkboxId}
                    type="checkbox"
                    className="checkbox checkbox-sm"
                    checked={movable && selected.has(op.id)}
                    disabled={!movable || pending}
                    onChange={() => toggle(op.id)}
                  />
                  <label htmlFor={checkboxId} className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2">
                    <span className="text-sm font-medium text-fd-ink">{label(op)}</span>
                    <span className="truncate text-sm text-fd-body">{op.name}</span>
                    <span className="truncate text-xs text-fd-mute">{op.work_center_name}</span>
                  </label>
                  {(blocker || alreadyThere) && (
                    <span className="shrink-0 text-xs text-fd-mute">{blocker ?? 'Already there'}</span>
                  )}
                </li>
              );
            })}
          </ul>
        </fieldset>

        <FormField label="Note (optional)">
          {field => (
            <textarea
              {...field}
              className={`${FIELD} min-h-16`}
              maxLength={500}
              value={note}
              onChange={e => setNote(e.target.value)}
              placeholder="e.g. Fit-Up #1 is down for repair"
              disabled={pending}
            />
          )}
        </FormField>
      </div>

      <div className="mt-5 flex justify-end gap-2">
        <Button variant="secondary" onClick={close} disabled={pending}>
          Cancel
        </Button>
        <LoadingButton loading={pending} onClick={submit} disabled={!target || toMove.length === 0}>
          {toMove.length === 0 ? 'Move steps' : `Move ${toMove.length} step${toMove.length === 1 ? '' : 's'}`}
        </LoadingButton>
      </div>
    </Modal>
  );
}
