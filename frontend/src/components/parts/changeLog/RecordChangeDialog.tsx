/**
 * Record an engineering change, or suggest one — the two creates behind `POST /part-change-log`.
 *
 * - An ENGINEERING CHANGE (Admin / Manager or the Engineering grant) is a deviation Werco made
 *   from the customer drawing: what changed, on which item, for all future units or this unit only.
 * - A FLOOR SUGGESTION (any signed-in person, owner decision Q5) is a request for engineering to
 *   decide. The kiosk door is PR 5.
 *
 * NON-OPTIMISTIC: the server snapshots the part revision and the item's find #, checks every link
 * and may refuse. Nothing is shown as saved until it answers; a refusal shows its `detail` and
 * keeps the typed values. Unsaved text is guarded by `useUnsavedChanges`.
 *
 * IDEMPOTENT: each open of the dialog mints one `request_key` and sends it on every submit, so a
 * retry after a lost response returns the entry the first attempt created instead of a second one.
 *
 * FROM A BOM ROW (PR 4c, `fromBomItem`): the item is locked to that line, the kind is an
 * engineering change, and the form gains the component's document, an ECO and an optional bump of
 * the COMPONENT's revision (`BomItemChangeSection`). It then posts `POST /parts/{id}/change-log`,
 * where the entry and the bump commit together or not at all.
 *
 * SUB-ASSEMBLY BOM COPY (PR 9): when the bumped component has its own BOM and the user may copy
 * (`canCopyBomRevision`), a ticked-by-default box asks for its active BOM to be copied to the new
 * revision. That is a SECOND request (`POST /parts/{component}/bom-revision-copy`), sent only after
 * the change saved (201, or a 200 replay) — never when the box is unticked, there was no bump, or
 * the change failed. It is not atomic with the change on purpose (owner Q2): a failed copy leaves
 * the change recorded and the component bumped, says so in a WARNING toast (never an error toast for
 * the saved change), and the component's BOM tab shows the copy prompt. A 409 whose cause is that
 * the copy already exists (a replay, a second tab) is re-read and reported as INFO.
 */

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Modal, FormField, Button, LoadingButton, ComboBox, useToast } from '../../ui';
import api from '../../../services/api';
import type { Part } from '../../../types';
import type { BOMItem } from '../../../types/engineering';
import type { BomItemChangeState } from './BomItemChangeSection';
import type {
  PartBomChangeRecordResponse,
  PartChangeEntryDetail,
  PartChangeKind,
  PartChangeScope,
} from '../../../types/partChange';
import { toDisplayString } from '../../../utils/apiError';
import { getCentralTodayISODate } from '../../../utils/centralTime';
import { sameRevisionLabel } from '../../../utils/revisionLabel';
import { deadComponentCopyNote } from '../../../utils/deadComponent';
import { useUnsavedChanges } from '../../../hooks/useUnsavedChanges';
import { WorkOrderForPartPicker } from '../../workorders/WorkOrderForPartPicker';
import { BomItemChangeFields, BomItemHeader, BomItemUploadModal, useBomItemChange } from './BomItemChangeSection';
import { carriedChangesNote } from '../RevisionCarryDisclosure';

interface RecordChangeDialogProps {
  open: boolean;
  kind: PartChangeKind;
  part: Pick<Part, 'id' | 'part_number' | 'revision'>;
  /** The unit's BOM lines, for the item picker. */
  bomItems: BOMItem[];
  /** Pre-select an item (e.g. opened from a BOM row). */
  initialBomItemId?: number | null;
  onClose: () => void;
  /** Receives the SERVER's entry. */
  onSaved: (entry: PartChangeEntryDetail) => void;
  /**
   * Opened from a BOM row (PR 4c): lock the item to this line of the unit's own BOM and offer the
   * component's document, an ECO and a component revision bump. Only with `kind` engineering_change.
   */
  fromBomItem?: BOMItem | null;
  /** Show the document picker (the `/documents` route gate). */
  canViewDocuments?: boolean;
  /** Offer "Upload new" next to the document picker (`canUploadDocuments`). */
  canUploadDocuments?: boolean;
  /**
   * `canCopyBomRevision` (Admin / Manager / Supervisor by role): offer to copy a bumped
   * sub-assembly's active BOM to its new revision (PR 9). The Engineering grant alone does not.
   */
  canCopyBomRevision?: boolean;
}

type BomCopyRequest = NonNullable<BomItemChangeState['bomCopyRequest']>;
type ShowToast = ReturnType<typeof useToast>['showToast'];

/**
 * The follow-up copy after a saved sub-assembly bump. Never throws: every outcome is a toast, and
 * none of them undoes or hides the change that was already recorded.
 */
export async function copyBumpedSubAssemblyBom(request: BomCopyRequest, showToast: ShowToast): Promise<void> {
  const { componentPartId, partNumber, label, reason } = request;
  try {
    const result = await api.copyBomToCurrentRevision(componentPartId, {
      reason,
      expected_revision: label,
      source_bom_id: null,
    });
    const copied = result.copied_line_count ?? 0;
    // PR 12b: dead component lines on the new draft never refuse the copy; the toast warns instead.
    const deadNote = deadComponentCopyNote(result.dead_component_lines);
    showToast(
      deadNote ? 'warning' : 'success',
      `${partNumber}'s BOM copied to a draft at Rev ${result.revision ?? label} (${copied} line${copied === 1 ? '' : 's'}).` +
        (deadNote ? ` ${deadNote}` : '')
    );
  } catch (err: any) {
    // The server's sentence, verbatim, minus its closing period (the toast adds its own).
    const detail = (toDisplayString(err?.response?.data?.detail) || 'the copy request failed').replace(/[.\s]+$/, '');
    if (err?.response?.status === 409) {
      // A 409 may only mean the copy is already there (a replayed save, a second tab): re-read the
      // component's live BOMs before calling it a failure.
      try {
        const boms = await api.getPartBOMs(componentPartId);
        if (boms.some(row => sameRevisionLabel(row.revision, label))) {
          showToast('info', `${partNumber} already has a BOM at Rev ${label}.`);
          return;
        }
      } catch {
        // Fall through to the warning: the re-read could not show the copy exists.
      }
    }
    showToast(
      'warning',
      `Change recorded and ${partNumber} moved to Rev ${label}, but its BOM was not copied: ${detail}. ` +
        `Copy it from ${partNumber}'s BOM tab.`
    );
  }
}

const TITLE_MAX = 200;

/** A fresh idempotency key: a UUID, or a same-charset fallback where `randomUUID` is missing. */
export function newChangeRequestKey(): string {
  return globalThis.crypto?.randomUUID?.() || `change-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

export function bomItemOptions(items: BOMItem[]) {
  return [...items]
    .sort((a, b) => a.item_number - b.item_number)
    .map(item => ({
      value: String(item.id),
      label: `${item.find_number || item.item_number} — ${item.component_part?.part_number ?? `Part ${item.component_part_id}`}`,
      hint: item.component_part?.name ?? '',
      group: item.splice_group ? `Splice ${item.splice_group}` : undefined,
    }));
}

export function RecordChangeDialog({
  open,
  kind,
  part,
  bomItems,
  initialBomItemId = null,
  onClose,
  onSaved,
  fromBomItem = null,
  canViewDocuments = false,
  canUploadDocuments = false,
  canCopyBomRevision = false,
}: RecordChangeDialogProps) {
  const { showToast } = useToast();
  const fromBom = !!fromBomItem && kind === 'engineering_change';
  const isEngineering = kind === 'engineering_change';
  const bomChange = useBomItemChange({
    open,
    unitPartId: part.id,
    item: fromBom ? fromBomItem : null,
    canViewDocuments,
    canUploadDocuments,
    canCopyBom: canCopyBomRevision,
  });
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [bomItemId, setBomItemId] = useState('');
  const [scope, setScope] = useState<PartChangeScope>('all_units');
  const [workOrderId, setWorkOrderId] = useState('');
  const [unitNumber, setUnitNumber] = useState('');
  const [occurredOn, setOccurredOn] = useState('');
  const [pending, setPending] = useState(false);
  // One key per open: kept across retries (a lost 201 replays as 200), replaced on the next open.
  const requestKey = useRef<string>('');

  const initialItem =
    fromBom && fromBomItem ? String(fromBomItem.id) : initialBomItemId ? String(initialBomItemId) : '';
  useEffect(() => {
    if (!open) return;
    requestKey.current = newChangeRequestKey();
    setTitle('');
    setDescription('');
    setBomItemId(initialItem);
    setScope('all_units');
    setWorkOrderId('');
    setUnitNumber('');
    setOccurredOn(getCentralTodayISODate());
    setPending(false);
  }, [open, initialItem]);

  const isDirty =
    open &&
    (title.trim() !== '' ||
      description.trim() !== '' ||
      bomItemId !== initialItem ||
      scope !== 'all_units' ||
      workOrderId !== '' ||
      unitNumber.trim() !== '' ||
      bomChange.isDirty);
  const { confirmDiscard, markSaved } = useUnsavedChanges(isDirty);

  const itemOptions = useMemo(() => bomItemOptions(bomItems), [bomItems]);

  const trimmedTitle = title.trim();
  const trimmedDescription = description.trim();
  const trimmedUnit = unitNumber.trim();
  const unitRequired = isEngineering && scope === 'this_unit_only';
  const canSubmit =
    !!trimmedTitle &&
    !!trimmedDescription &&
    (!unitRequired || !!trimmedUnit) &&
    !pending &&
    // From a BOM row: never while a stacked upload is running, never with a half-filled bump.
    (!fromBom || (!bomChange.uploadBusy && !bomChange.bumpBlocker));

  const requestClose = () => {
    if (pending || (fromBom && bomChange.uploadBusy)) return;
    if (confirmDiscard()) onClose();
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setPending(true);
    if (!requestKey.current) requestKey.current = newChangeRequestKey();
    // What the follow-up copy will send, fixed at submit time with the bump it follows.
    const bomCopy = fromBom ? bomChange.bomCopyRequest : null;
    try {
      const saved =
        fromBom && fromBomItem
          ? await api.recordPartChangeFromBom(part.id, {
              bom_item_id: fromBomItem.id,
              title: trimmedTitle,
              description: trimmedDescription,
              document_id: bomChange.documentId ? Number(bomChange.documentId) : null,
              eco_id: bomChange.ecoId ? Number(bomChange.ecoId) : null,
              work_order_id: workOrderId ? Number(workOrderId) : null,
              unit_number: trimmedUnit || null,
              scope,
              occurred_on: occurredOn || null,
              request_key: requestKey.current,
              bump: bomChange.bumpPayload,
            })
          : await api.createPartChangeEntry({
              part_id: part.id,
              kind,
              title: trimmedTitle,
              description: trimmedDescription,
              bom_item_id: bomItemId ? Number(bomItemId) : null,
              work_order_id: workOrderId ? Number(workOrderId) : null,
              unit_number: trimmedUnit || null,
              scope: isEngineering ? scope : 'all_units',
              occurred_on: isEngineering ? occurredOn || null : null,
              request_key: requestKey.current,
            });
      markSaved();
      // What the SERVER saved decides the bump, never the form: a retry after a lost response
      // replays the earlier entry (same request key), which may carry no bump or another label.
      // `component_part_revision_id` is set on the BOM door only when a bump produced a revision row.
      const savedBump =
        fromBom && saved.component_part_revision_id && saved.component_revision ? saved.component_revision : null;
      const bumped = savedBump ? ` · ${saved.component_part_number ?? 'component'} now Rev ${savedBump}` : '';
      // PR 11: what the component bump carried, read by the server from the record (a replay
      // answers the same ids). Any carried change makes the outcome a WARNING: the change was
      // recorded, but it left re-confirmation work for engineering on the component.
      const carriedIds: number[] | undefined = fromBom
        ? (saved as PartBomChangeRecordResponse).component_carried_forward_entry_ids
        : undefined;
      const componentCarried = Array.isArray(carriedIds) ? carriedIds.length : 0;
      if (isEngineering && componentCarried > 0) {
        showToast(
          'warning',
          `${saved.label} recorded${bumped}. ${carriedChangesNote(componentCarried, saved.component_part_number ?? undefined)}`
        );
      } else {
        showToast('success', isEngineering ? `${saved.label} recorded${bumped}` : `${saved.label} sent to engineering`);
      }
      // The change is saved: the copy is its own request and its own outcome (never a rollback).
      if (bomCopy && savedBump && saved.component_part_id === bomCopy.componentPartId) {
        await copyBumpedSubAssemblyBom({ ...bomCopy, label: savedBump.trim().toUpperCase() }, showToast);
      }
      onSaved(saved);
    } catch (err: any) {
      // The dialog stays open on every refusal (incl. the badge-only 403): the server's own words.
      // A 409 from the BOM door means the component's revision or its where-used list moved since the
      // dialog opened: re-read both so the next submit is not the same stale request.
      if (fromBom && err?.response?.status === 409) bomChange.refreshAfterConflict();
      showToast(
        'error',
        toDisplayString(err?.response?.data?.detail) ||
          (isEngineering ? 'Could not record the change.' : 'Could not send the suggestion.')
      );
    } finally {
      setPending(false);
    }
  };

  const heading = isEngineering ? 'Record engineering change' : 'Suggest a change';

  return (
    <Modal open={open} onClose={requestClose} size="2xl" ariaLabelledBy="record-change-title">
      <h2 id="record-change-title" className="text-lg font-semibold text-white">
        {heading}
      </h2>
      <p className="mt-1 text-sm text-slate-400">
        {part.part_number} · Rev <span className="tabular-nums">{part.revision}</span>.{' '}
        {isEngineering
          ? 'A change Werco made from the customer drawing. Someone who did not write it verifies it on a unit.'
          : 'Engineering reviews the suggestion and decides it; you can follow it on this tab.'}
      </p>
      <form onSubmit={handleSubmit} className="mt-4 space-y-3">
        {fromBom ? (
          <BomItemHeader state={bomChange} />
        ) : (
          <FormField label="Item" help="The BOM line it concerns. Leave empty for the whole unit.">
            {field => (
              <ComboBox
                id={field.id}
                ariaDescribedBy={field['aria-describedby']}
                options={itemOptions}
                value={bomItemId}
                onChange={setBomItemId}
                emptyOptionLabel="Whole unit"
                placeholder="Search by find # or part number…"
                noResultsLabel="No BOM line matches"
              />
            )}
          </FormField>
        )}
        <FormField label="Summary" required>
          {field => (
            <input
              {...field}
              className="input"
              maxLength={TITLE_MAX}
              value={title}
              onChange={e => setTitle(e.target.value)}
              autoComplete="off"
            />
          )}
        </FormField>
        <FormField
          label={isEngineering ? 'What changed' : 'What should change, and why'}
          required
          help={isEngineering ? 'The customer original and the Werco change, with dimensions.' : undefined}
        >
          {field => (
            <textarea
              {...field}
              className="input"
              rows={4}
              value={description}
              onChange={e => setDescription(e.target.value)}
            />
          )}
        </FormField>
        {isEngineering && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <FormField label="Applies to">
              {field => (
                <select
                  {...field}
                  className="input"
                  value={scope}
                  onChange={e => setScope(e.target.value as PartChangeScope)}
                >
                  <option value="all_units">All future units</option>
                  <option value="this_unit_only">This unit # only</option>
                </select>
              )}
            </FormField>
            <FormField label="Date of change">
              {field => (
                <input
                  {...field}
                  type="date"
                  className="input tabular-nums"
                  value={occurredOn}
                  onChange={e => setOccurredOn(e.target.value)}
                />
              )}
            </FormField>
          </div>
        )}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <FormField label="Work order" help="Optional: the job it came up on.">
            {field => (
              <WorkOrderForPartPicker
                id={field.id}
                aria-describedby={field['aria-describedby']}
                partId={part.id}
                value={workOrderId}
                emptyOptionLabel="No work order"
                onChange={(next, workOrder) => {
                  setWorkOrderId(next);
                  if (workOrder?.unit_number && !unitNumber.trim()) setUnitNumber(workOrder.unit_number);
                }}
              />
            )}
          </FormField>
          <FormField
            label="Unit #"
            required={unitRequired}
            help={unitRequired ? 'Required when the change applies to this unit only.' : undefined}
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
        </div>
        {fromBom && <BomItemChangeFields state={bomChange} disabled={pending} />}
        <div className="flex justify-end gap-2 pt-1">
          <Button variant="secondary" type="button" onClick={requestClose} disabled={pending}>
            Cancel
          </Button>
          <LoadingButton type="submit" loading={pending} disabled={!canSubmit}>
            {isEngineering ? 'Record change' : 'Send suggestion'}
          </LoadingButton>
        </div>
      </form>
      {fromBom && <BomItemUploadModal state={bomChange} />}
    </Modal>
  );
}

export default RecordChangeDialog;
