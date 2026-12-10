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
 */

import React, { useEffect, useMemo, useState } from 'react';
import { Modal, FormField, Button, LoadingButton, ComboBox, useToast } from '../../ui';
import api from '../../../services/api';
import type { Part } from '../../../types';
import type { BOMItem } from '../../../types/engineering';
import type { PartChangeEntryDetail, PartChangeKind, PartChangeScope } from '../../../types/partChange';
import { toDisplayString } from '../../../utils/apiError';
import { getCentralTodayISODate } from '../../../utils/centralTime';
import { useUnsavedChanges } from '../../../hooks/useUnsavedChanges';
import { WorkOrderForPartPicker } from '../../workorders/WorkOrderForPartPicker';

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
}

const TITLE_MAX = 200;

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
}: RecordChangeDialogProps) {
  const { showToast } = useToast();
  const isEngineering = kind === 'engineering_change';
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [bomItemId, setBomItemId] = useState('');
  const [scope, setScope] = useState<PartChangeScope>('all_units');
  const [workOrderId, setWorkOrderId] = useState('');
  const [unitNumber, setUnitNumber] = useState('');
  const [occurredOn, setOccurredOn] = useState('');
  const [pending, setPending] = useState(false);

  const initialItem = initialBomItemId ? String(initialBomItemId) : '';
  useEffect(() => {
    if (!open) return;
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
      unitNumber.trim() !== '');
  const { confirmDiscard, markSaved } = useUnsavedChanges(isDirty);

  const itemOptions = useMemo(() => bomItemOptions(bomItems), [bomItems]);

  const trimmedTitle = title.trim();
  const trimmedDescription = description.trim();
  const trimmedUnit = unitNumber.trim();
  const unitRequired = isEngineering && scope === 'this_unit_only';
  const canSubmit =
    !!trimmedTitle && !!trimmedDescription && (!unitRequired || !!trimmedUnit) && !pending;

  const requestClose = () => {
    if (pending) return;
    if (confirmDiscard()) onClose();
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setPending(true);
    try {
      const saved = await api.createPartChangeEntry({
        part_id: part.id,
        kind,
        title: trimmedTitle,
        description: trimmedDescription,
        bom_item_id: bomItemId ? Number(bomItemId) : null,
        work_order_id: workOrderId ? Number(workOrderId) : null,
        unit_number: trimmedUnit || null,
        scope: isEngineering ? scope : 'all_units',
        occurred_on: isEngineering ? occurredOn || null : null,
      });
      markSaved();
      showToast('success', isEngineering ? `${saved.label} recorded` : `${saved.label} sent to engineering`);
      onSaved(saved);
    } catch (err: any) {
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
        <div className="flex justify-end gap-2 pt-1">
          <Button variant="secondary" type="button" onClick={requestClose} disabled={pending}>
            Cancel
          </Button>
          <LoadingButton type="submit" loading={pending} disabled={!canSubmit}>
            {isEngineering ? 'Record change' : 'Send suggestion'}
          </LoadingButton>
        </div>
      </form>
    </Modal>
  );
}

export default RecordChangeDialog;
