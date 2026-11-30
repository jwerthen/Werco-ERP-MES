/**
 * Refresh a work order template — re-capture its stored plan from a live work order.
 *
 * A template keeps its own copy of the plan, captured when it was saved (owner
 * decision 2026-11-30), so edits to the job it came from do not reach it on their
 * own. This dialog is how a planner takes them in ON PURPOSE: it calls
 * `POST /work-order-templates/{id}/refresh`, the only verb that changes what a
 * template produces. The work order it reads is not modified.
 *
 * The work order defaults to the template's current source ("take that job's
 * latest edits"). The planner may pick a different one — a better exemplar —
 * through the shared `EntityPicker`, and the template's source moves to it. A
 * source that has since been deleted cannot be captured from (the server answers
 * 404, the same rule as saving a template), so then the picker starts empty and
 * the dialog says why.
 *
 * SERVER-GATED, THEREFORE NON-OPTIMISTIC. When the plan is stored, the row's
 * `plan.plan_captured_at` is sent as `expected_plan_captured_at`, so a template someone
 * else refreshed in the meantime answers 409 instead of being overwritten unseen. A
 * legacy template whose plan is not stored yet sends no guard. Nothing is painted
 * before the server answers: `pending` holds the spinner, disables Cancel and
 * refuses backdrop/Escape dismissal. The caller decides what to do with a refusal
 * (toast it, and on a stale 409 close and re-read the catalog).
 */

import React, { useEffect, useId, useState } from 'react';
import { Button, FormField, LoadingButton, Modal } from '../ui';
import EntityPicker from '../operations/EntityPicker';
import { formatCentralDateTime, toDate } from '../../utils/centralTime';
import type { WorkOrderTemplate, WorkOrderTemplateRefreshPayload } from '../../types';

/** Mirrors `WorkOrderTemplateRefreshRequest.reason`'s `max_length`. */
export const TEMPLATE_REFRESH_REASON_MAX_LENGTH = 500;

export interface RefreshTemplateModalProps {
  /** `null` while closed; the template being refreshed. */
  template: WorkOrderTemplate | null;
  pending: boolean;
  onCancel: () => void;
  onSubmit: (payload: WorkOrderTemplateRefreshPayload) => void;
}

/** "Plan captured Nov 30, 2026, 9:14 AM" — or null when there is no captured plan. */
export function planCapturedLabel(template: WorkOrderTemplate): string | null {
  const captured = template.plan.plan_captured_at;
  if (!captured || !toDate(captured)) return null;
  return `Plan captured ${formatCentralDateTime(captured)}`;
}

export default function RefreshTemplateModal({ template, pending, onCancel, onSubmit }: RefreshTemplateModalProps) {
  const titleId = useId();
  const [workOrderId, setWorkOrderId] = useState('');
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');

  const templateId = template?.id ?? null;
  const sourceId = template?.source_work_order_id ?? null;
  const sourceDeleted = template?.plan.source_work_order_deleted === true;
  const sourceLabel = template?.plan.source_work_order_number ?? (sourceId != null ? `work order #${sourceId}` : '');

  // Reset on every open. A deleted source cannot be captured from, so it is not
  // offered as the default — the planner picks a live job instead.
  useEffect(() => {
    if (templateId == null) return;
    setWorkOrderId(sourceDeleted || sourceId == null ? '' : String(sourceId));
    setReason('');
    setError('');
  }, [templateId, sourceId, sourceDeleted]);

  const close = () => {
    if (pending) return;
    onCancel();
  };

  const handleSubmit = () => {
    if (pending || !template) return;
    const picked = Number(workOrderId);
    if (!workOrderId || !Number.isInteger(picked) || picked <= 0) {
      setError('Pick the work order to capture the plan from.');
      return;
    }
    setError('');
    const payload: WorkOrderTemplateRefreshPayload = {};
    // Omitted for the current source: that is the server's own default, and the
    // body then says exactly "re-capture from where it came from".
    if (picked !== template.source_work_order_id) payload.work_order_id = picked;
    const trimmedReason = reason.trim();
    if (trimmedReason) payload.reason = trimmedReason;
    // The CAS guard only for a STORED plan. A template saved before plans were stored
    // (`plan_stored: false`) has no stored capture time to match, so echoing one would
    // make every refresh of it a 409; the server ignores the guard there anyway.
    if (template.plan.plan_stored && template.plan.plan_captured_at) {
      payload.expected_plan_captured_at = template.plan.plan_captured_at;
    }
    onSubmit(payload);
  };

  const capturedLabel = template ? planCapturedLabel(template) : null;

  return (
    <Modal
      open={template !== null}
      onClose={close}
      size="lg"
      padded={false}
      scroll={false}
      closeOnBackdrop={!pending}
      closeOnEscape={!pending}
      ariaLabelledBy={titleId}
    >
      {template && (
        <>
          <div className="modal-header">
            <h3 id={titleId} className="text-lg font-semibold">
              Refresh template — {template.name}
            </h3>
          </div>

          <div className="modal-body max-h-[70vh] space-y-4 overflow-y-auto">
            <div
              data-testid="refresh-template-explainer"
              className="rounded-sm border border-fd-line bg-fd-sunken/40 px-3 py-2 text-xs text-slate-400"
            >
              Replaces the plan this template keeps with a fresh capture of the work order you pick — its operations and
              instructions, laser nests and open material ties as they stand now. Drafts already created from the
              template, and the work order itself, are not changed.
              {capturedLabel ? (
                <>
                  {' '}
                  <span className="text-slate-300">{capturedLabel}</span> from{' '}
                  <span className="font-mono text-slate-300">{sourceLabel}</span>.
                </>
              ) : null}
            </div>

            {sourceDeleted ? (
              <p data-testid="refresh-template-source-deleted" className="text-xs text-slate-400">
                Saved from <span className="font-mono">{sourceLabel}</span>, since deleted. A deleted work order cannot
                be captured from, so pick a live one.
              </p>
            ) : null}

            <FormField
              label="Capture the plan from"
              required
              help={
                sourceDeleted
                  ? 'The template’s source moves to the work order you pick.'
                  : `Defaults to ${sourceLabel}, to take in its latest edits. Pick another work order to capture from it instead — the template’s source moves to it.`
              }
            >
              {field => (
                <EntityPicker
                  kind="workOrder"
                  id={field.id}
                  aria-describedby={field['aria-describedby']}
                  value={workOrderId}
                  onChange={setWorkOrderId}
                  disabled={pending}
                  pinned={!sourceDeleted && sourceId != null ? { value: String(sourceId), label: sourceLabel } : null}
                />
              )}
            </FormField>

            <FormField
              label="Reason"
              help={`Optional. Recorded on the audit trail for this change (max ${TEMPLATE_REFRESH_REASON_MAX_LENGTH} characters).`}
            >
              {field => (
                <textarea
                  {...field}
                  rows={2}
                  className="input"
                  maxLength={TEMPLATE_REFRESH_REASON_MAX_LENGTH}
                  disabled={pending}
                  value={reason}
                  onChange={e => setReason(e.target.value)}
                />
              )}
            </FormField>

            {error && (
              <div
                role="alert"
                data-testid="refresh-template-error"
                className="rounded-sm border border-red-500/60 bg-red-500/10 px-4 py-3 text-sm font-semibold text-red-300"
              >
                {error}
              </div>
            )}
          </div>

          <div className="modal-footer">
            <Button variant="secondary" onClick={close} disabled={pending}>
              Cancel
            </Button>
            <LoadingButton loading={pending} loadingText="Refreshing…" onClick={handleSubmit}>
              Refresh plan
            </LoadingButton>
          </div>
        </>
      )}
    </Modal>
  );
}
