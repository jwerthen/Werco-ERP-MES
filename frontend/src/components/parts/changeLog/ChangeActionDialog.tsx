/**
 * The decision verbs on one change-log entry, one dialog per verb:
 *
 * - `respond`     — reply to / decide a floor suggestion (under review / approved / rejected).
 * - `implemented` — close a suggestion by naming the engineering change that carried it out.
 * - `verify`      — confirm an engineering change on a real unit: a work order of THIS part, its
 *                   unit #, never by the author or an editor (the server answers 403 either way).
 *                   PR 13: a `needs_reconfirmation` change may be verified on a job of its OLD
 *                   revision; the server records the event and leaves the status (engineering
 *                   still re-confirms), and refuses a new-revision job with a 409 shown verbatim.
 * - `withdraw` / `supersede` — retire an engineering change, with a reason. Nothing is deleted.
 *
 * NON-OPTIMISTIC: every verb carries `expected_version` (409 on a stale read) and may be refused
 * by role, grant or state, so the dialog waits for the server and shows its `detail` verbatim on
 * a refusal, keeping the typed values. On success the caller receives the SERVER's entry.
 */

import React, { useEffect, useMemo, useState } from 'react';
import { Modal, FormField, Button, LoadingButton, ComboBox, useToast } from '../../ui';
import api from '../../../services/api';
import type { PartChangeDecision, PartChangeEntry, PartChangeEntryDetail } from '../../../types/partChange';
import { toDisplayString } from '../../../utils/apiError';
import { useUnsavedChanges } from '../../../hooks/useUnsavedChanges';
import { PART_CHANGE_STATUS_LABELS, PART_CHANGE_SCOPE_LABELS, changeEntryTitle } from '../../../utils/partChangeLabels';
import { WorkOrderForPartPicker, WorkOrderForPartOption } from '../../workorders/WorkOrderForPartPicker';

/** A suggestion can move to any other decision; a revisited decision is allowed by the server. */
const DECISIONS: PartChangeDecision[] = ['under_review', 'approved', 'rejected'];

export type ChangeAction = 'respond' | 'verify' | 'implemented' | 'withdraw' | 'supersede';

interface ChangeActionDialogProps {
  action: ChangeAction | null;
  entry: PartChangeEntry & Pick<PartChangeEntryDetail, 'nest_work_orders'>;
  onClose: () => void;
  onDone: (entry: PartChangeEntryDetail) => void;
  /**
   * Verify only: the work order to pre-select — "Verify on this WO" from the work-order page or the
   * single-operator kiosk's running job (PR 5b). Still editable, and still offered in the picker
   * even when it is not one of the part's own work orders (a component or laser job). The server
   * decides whether it qualifies.
   */
  presetWorkOrder?: WorkOrderForPartOption | null;
}

const TITLES: Record<ChangeAction, string> = {
  respond: 'Respond to suggestion',
  verify: 'Mark verified in production',
  implemented: 'Mark implemented',
  withdraw: 'Withdraw change',
  supersede: 'Supersede change',
};

const SUBMIT_LABELS: Record<ChangeAction, string> = {
  respond: 'Save response',
  verify: 'Mark verified',
  implemented: 'Mark implemented',
  withdraw: 'Withdraw',
  supersede: 'Supersede',
};

const SUCCESS: Record<ChangeAction, string> = {
  respond: 'Response saved',
  verify: 'Marked verified',
  implemented: 'Marked implemented',
  withdraw: 'Change withdrawn',
  supersede: 'Change superseded',
};

export function ChangeActionDialog({ action, entry, onClose, onDone, presetWorkOrder }: ChangeActionDialogProps) {
  const { showToast } = useToast();
  const open = action !== null;
  const [text, setText] = useState('');
  const [decision, setDecision] = useState<'' | PartChangeDecision>('');
  const [workOrderId, setWorkOrderId] = useState('');
  const [unitNumber, setUnitNumber] = useState('');
  /** Implemented: the engineering change that carried it out. Supersede: the one that replaces it. */
  const [linkedId, setLinkedId] = useState('');
  const [candidates, setCandidates] = useState<PartChangeEntry[] | null>(null);
  const [candidatesError, setCandidatesError] = useState(false);
  const [pending, setPending] = useState(false);

  useEffect(() => {
    if (!open) return;
    setText('');
    setDecision('');
    // The preset seeds the form once per open; a later prop change does not overwrite a pick.
    const preset = action === 'verify' ? presetWorkOrder : null;
    setWorkOrderId(preset ? String(preset.id) : '');
    setUnitNumber(
      entry.scope === 'this_unit_only' ? (entry.unit_number ?? '') : preset ? (preset.unit_number ?? '') : ''
    );
    setLinkedId('');
    setPending(false);
  }, [open, action, entry.id, entry.scope, entry.unit_number]);

  // Implemented / supersede: the same part's other engineering changes that are not withdrawn.
  const needsCandidates = action === 'implemented' || action === 'supersede';
  useEffect(() => {
    if (!needsCandidates) return;
    let cancelled = false;
    setCandidates(null);
    setCandidatesError(false);
    api
      .getPartChangeLog(entry.part_id, { kind: 'engineering_change', limit: 200 })
      .then(result => {
        if (!cancelled) setCandidates(result.items.filter(row => row.status !== 'withdrawn' && row.id !== entry.id));
      })
      .catch(() => {
        if (!cancelled) setCandidatesError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [needsCandidates, entry.part_id, entry.id]);

  const candidateOptions = useMemo(
    () =>
      (candidates ?? []).map(row => ({
        value: String(row.id),
        label: `${row.label} — ${changeEntryTitle(row)}`,
        hint: [row.find_number ? `Item ${row.find_number}` : '', PART_CHANGE_STATUS_LABELS[row.status] ?? row.status]
          .filter(Boolean)
          .join(' · '),
      })),
    [candidates]
  );

  const presetId = action === 'verify' && presetWorkOrder ? String(presetWorkOrder.id) : '';
  const isDirty = open && (text.trim() !== '' || decision !== '' || workOrderId !== presetId || linkedId !== '');
  const { confirmDiscard, markSaved } = useUnsavedChanges(isDirty);

  /** PR 13: verifying a carried change on an old-revision job — the status does not move. */
  const awaitingReconfirmation = entry.status === 'needs_reconfirmation';
  const trimmed = text.trim();
  const trimmedUnit = unitNumber.trim();
  let valid = false;
  if (action === 'respond') valid = !!trimmed;
  else if (action === 'verify') valid = !!workOrderId && (entry.scope !== 'this_unit_only' || !!trimmedUnit);
  else if (action === 'implemented') valid = !!linkedId;
  else if (action === 'withdraw' || action === 'supersede') valid = !!trimmed;
  const canSubmit = valid && !pending;

  const requestClose = () => {
    if (pending) return;
    if (confirmDiscard()) onClose();
  };

  const run = (): Promise<PartChangeEntryDetail> => {
    const expected_version = entry.version;
    switch (action) {
      case 'respond':
        return api.respondPartChangeEntry(entry.id, {
          expected_version,
          response_text: trimmed,
          decision: decision || null,
        });
      case 'verify':
        return api.verifyPartChangeEntry(entry.id, {
          expected_version,
          work_order_id: Number(workOrderId),
          unit_number: trimmedUnit || null,
          note: trimmed || null,
        });
      case 'implemented':
        return api.markPartChangeImplemented(entry.id, {
          expected_version,
          implemented_by_entry_id: Number(linkedId),
          note: trimmed || null,
        });
      case 'withdraw':
        return api.withdrawPartChangeEntry(entry.id, { expected_version, reason: trimmed });
      default:
        return api.supersedePartChangeEntry(entry.id, {
          expected_version,
          reason: trimmed,
          superseded_by_entry_id: linkedId ? Number(linkedId) : null,
        });
    }
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit || !action) return;
    setPending(true);
    try {
      const saved = await run();
      markSaved();
      const message =
        action === 'verify' && awaitingReconfirmation
          ? 'Verified on this job; re-confirmation still pending'
          : SUCCESS[action];
      showToast('success', `${message} — ${saved.label}`);
      onDone(saved);
    } catch (err: any) {
      showToast('error', toDisplayString(err?.response?.data?.detail) || 'The change log could not be updated.');
    } finally {
      setPending(false);
    }
  };

  if (!action) return null;

  return (
    <Modal open={open} onClose={requestClose} size="xl" ariaLabelledBy="change-action-title">
      <h2 id="change-action-title" className="text-lg font-semibold text-white">
        {TITLES[action]}
      </h2>
      <p className="mt-1 text-sm text-slate-400">
        <span className="tabular-nums">{entry.label}</span> · {changeEntryTitle(entry)}
      </p>
      <form onSubmit={handleSubmit} className="mt-4 space-y-3">
        {action === 'respond' && (
          <>
            <FormField label="Decision" help="Leave as “Reply only” to answer without changing the status.">
              {field => (
                <select
                  {...field}
                  className="input"
                  value={decision}
                  onChange={e => setDecision(e.target.value as '' | PartChangeDecision)}
                >
                  <option value="">Reply only</option>
                  {DECISIONS.filter(value => value !== entry.status).map(value => (
                    <option key={value} value={value}>
                      {PART_CHANGE_STATUS_LABELS[value]}
                    </option>
                  ))}
                </select>
              )}
            </FormField>
            <FormField label="Response" required>
              {field => (
                <textarea {...field} className="input" rows={4} value={text} onChange={e => setText(e.target.value)} />
              )}
            </FormField>
          </>
        )}

        {action === 'verify' && (
          <>
            <p className="border border-fd-line bg-fd-sunken px-3 py-2 text-xs text-slate-300">
              Confirm the change was built on a real unit of this part, its component, or the laser job that cuts its
              nest. You cannot verify a change you recorded or edited. Applies to:{' '}
              {PART_CHANGE_SCOPE_LABELS[entry.scope]}
              {entry.scope === 'this_unit_only' && entry.unit_number ? ` (unit ${entry.unit_number})` : ''}.
            </p>
            {awaitingReconfirmation && (
              <p
                data-testid="verify-old-revision-help"
                className="border border-fd-amber/30 bg-fd-amber/10 px-3 py-2 text-xs text-fd-amber"
              >
                This change is waiting for engineering to re-confirm it for the new revision. Verify it on a job built
                at Rev {entry.part_revision}, released before the revision change. The change stays &ldquo;needs
                re-confirmation&rdquo;; one verification clears the badge on every old-revision job.
              </p>
            )}
            <FormField
              label="Work order"
              required
              help="A work order of this part, of its component, or the laser job carrying its nest."
            >
              {field => (
                <WorkOrderForPartPicker
                  id={field.id}
                  aria-describedby={field['aria-describedby']}
                  partId={entry.part_id}
                  extraPartIds={entry.component_part_id ? [entry.component_part_id] : undefined}
                  extraWorkOrders={
                    presetWorkOrder ? [...(entry.nest_work_orders ?? []), presetWorkOrder] : entry.nest_work_orders
                  }
                  noResultsLabel="No work orders for this part, its component or its nest"
                  value={workOrderId}
                  onChange={(next, workOrder) => {
                    setWorkOrderId(next);
                    if (entry.scope !== 'this_unit_only') setUnitNumber(workOrder?.unit_number ?? '');
                  }}
                />
              )}
            </FormField>
            <FormField
              label="Unit #"
              required={entry.scope === 'this_unit_only'}
              help="Must match the work order's unit #."
            >
              {field => (
                <input
                  {...field}
                  className="input tabular-nums"
                  maxLength={50}
                  value={unitNumber}
                  onChange={e => setUnitNumber(e.target.value)}
                  autoComplete="off"
                />
              )}
            </FormField>
            <FormField label="Note">
              {field => (
                <textarea {...field} className="input" rows={2} value={text} onChange={e => setText(e.target.value)} />
              )}
            </FormField>
          </>
        )}

        {action === 'implemented' && (
          <>
            <FormField
              label="Implemented by"
              required
              help="The engineering change on this part that carried the suggestion out."
            >
              {field => (
                <ComboBox
                  id={field.id}
                  ariaDescribedBy={field['aria-describedby']}
                  options={candidateOptions}
                  value={linkedId}
                  onChange={setLinkedId}
                  disabled={candidates === null}
                  placeholder={candidates === null && !candidatesError ? 'Loading changes…' : 'Search changes…'}
                  noResultsLabel="No engineering change on this part — record one first"
                />
              )}
            </FormField>
            {candidatesError && (
              <p role="alert" className="text-sm text-red-300">
                Unable to load this part&apos;s engineering changes.
              </p>
            )}
            <FormField label="Note">
              {field => (
                <textarea {...field} className="input" rows={2} value={text} onChange={e => setText(e.target.value)} />
              )}
            </FormField>
          </>
        )}

        {action === 'supersede' && (
          <FormField label="Replaced by" help="Optional: the engineering change on this part that replaces it.">
            {field => (
              <ComboBox
                id={field.id}
                ariaDescribedBy={field['aria-describedby']}
                options={candidateOptions}
                value={linkedId}
                onChange={setLinkedId}
                disabled={candidates === null && !candidatesError}
                emptyOptionLabel="Not named"
                placeholder={candidates === null && !candidatesError ? 'Loading changes…' : 'Search changes…'}
                noResultsLabel="No other engineering change on this part"
              />
            )}
          </FormField>
        )}

        {(action === 'withdraw' || action === 'supersede') && (
          <FormField
            label="Reason"
            required
            help={
              action === 'supersede'
                ? 'Why it is replaced. The entry stays in the log.'
                : 'Why the change no longer applies. The entry stays in the log.'
            }
          >
            {field => (
              <textarea {...field} className="input" rows={3} value={text} onChange={e => setText(e.target.value)} />
            )}
          </FormField>
        )}

        <div className="flex justify-end gap-2 pt-1">
          <Button variant="secondary" type="button" onClick={requestClose} disabled={pending}>
            Cancel
          </Button>
          <LoadingButton
            type="submit"
            loading={pending}
            disabled={!canSubmit}
            variant={action === 'withdraw' ? 'danger' : 'primary'}
          >
            {SUBMIT_LABELS[action]}
          </LoadingButton>
        </div>
      </form>
    </Modal>
  );
}

export default ChangeActionDialog;
