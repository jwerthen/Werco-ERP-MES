/**
 * "Carry to same-as parts" (Unit Change Log PR 10b): copy one recorded / verified all-units
 * engineering change onto other members of its same-as group, each copy recorded on a unit whose
 * ACTIVE BOM lists that member (`POST /part-change-log/{id}/carry`).
 *
 * Every rule the server will apply is shown BEFORE the click, per target, from data the page
 * already reads: an inactive / deleted member is listed but disabled (the server would skip it), a
 * member that already has a copy shows that copy, and a member no unit's active BOM lists is
 * disabled with that reason (owner decision Q3: the server refuses it). A unit is pre-selected only
 * when exactly one qualifies, never guessed.
 *
 * NON-OPTIMISTIC: the confirm step is a `<ConfirmDialog pending>`, a refusal is shown verbatim and
 * keeps every pick, and the caller re-reads only on success. A partial result (skipped / already
 * carried / not verifiable yet / links dropped) is a `warning` toast, never `success`.
 */

import React, { useEffect, useMemo, useState } from 'react';
import { Modal, FormField, Button, ConfirmDialog, useToast } from '../../ui';
import api from '../../../services/api';
import type {
  PartChangeCarryOutcome,
  PartChangeCarryResult,
  PartChangeEntryDetail,
  PartChangeStatus,
} from '../../../types/partChange';
import type { PartSameAsMember } from '../../../types/partSameAs';
import type { PartWhereUsedRow } from '../../../types/engineering';
import { toDisplayString } from '../../../utils/apiError';
import { useUnsavedChanges } from '../../../hooks/useUnsavedChanges';
import { PART_CHANGE_STATUS_LABELS, changeEntryTitle } from '../../../utils/partChangeLabels';

/** One unit a target could be carried onto, with why it cannot be picked (null when it can). */
export interface CarryUnitOption {
  part_id: number;
  part_number: string;
  revision: string | null;
  blocked: string | null;
}

/**
 * The where-used rows of one target folded to one option per parent unit. A unit qualifies when
 * one of its rows is on its ACTIVE BOM (`bom_is_active`; an older API that omits the flag is left to
 * the server's 409), has a revision, and is not the source change's own unit.
 */
export function carryUnitOptions(rows: PartWhereUsedRow[], sourceUnitId: number | null): CarryUnitOption[] {
  const byParent = new Map<number, PartWhereUsedRow[]>();
  for (const row of rows) {
    const list = byParent.get(row.parent_part_id) ?? [];
    list.push(row);
    byParent.set(row.parent_part_id, list);
  }
  return Array.from(byParent.values())
    .map(list => {
      const first = list[0];
      const revision = (first.parent_part_revision ?? '').trim() || null;
      let blocked: string | null = null;
      if (sourceUnitId !== null && first.parent_part_id === sourceUnitId) {
        blocked = 'the change was recorded on this unit';
      } else if (!list.some(row => row.bom_is_active !== false)) {
        blocked = 'its active BOM does not list this part';
      } else if (!revision) {
        blocked = 'the unit has no revision';
      }
      return { part_id: first.parent_part_id, part_number: first.parent_part_number, revision, blocked };
    })
    .sort((a, b) => a.part_number.localeCompare(b.part_number));
}

/**
 * Why a member cannot be selected at all, or null. `carried` comes from the source's `carried_to`,
 * which lists only copies carried from THIS entry: a copy of a re-confirmation ancestor is not shown
 * here, so the server reports it as `already_carried` and the result toast says so (a warning).
 */
export function carryMemberBlock(
  member: PartSameAsMember,
  carried: PartChangeEntryDetail['carried_to']
): { reason: string; chip: string } | null {
  const copy = (carried ?? []).find(row => row.component_part_id === member.part_id);
  if (copy) {
    const status = PART_CHANGE_STATUS_LABELS[copy.status as PartChangeStatus] ?? copy.status;
    return {
      chip: 'Already carried',
      reason: `Already carried (${copy.label}, ${status.toLowerCase()}${
        copy.unit_part_number ? ` on ${copy.unit_part_number}` : ''
      })`,
    };
  }
  if (member.is_deleted) return { chip: 'Deleted', reason: 'Deleted — it would be skipped' };
  if (!member.is_active) return { chip: 'Inactive', reason: 'Inactive — it would be skipped' };
  return null;
}

/** The toast after a carry: `success` only when every target got a clean copy. */
export function carryResultToast(
  source: Pick<PartChangeEntryDetail, 'label'>,
  outcomes: PartChangeCarryOutcome[]
): { type: 'success' | 'warning'; message: string } {
  const created = outcomes.filter(row => row.outcome === 'created');
  const notes: string[] = [];
  for (const row of outcomes) {
    const part = row.component_part_number || `part ${row.component_part_id}`;
    if (row.outcome === 'already_carried') {
      notes.push(
        `${part} already has ${row.label ?? 'a copy'}${
          row.existing_unit_part_number ? ` on ${row.existing_unit_part_number}` : ''
        }`
      );
    } else if (row.outcome === 'skipped_inactive') {
      notes.push(`${part} skipped (inactive)`);
    } else if (row.outcome === 'skipped_deleted') {
      notes.push(`${part} skipped (deleted)`);
    } else {
      if (row.verifiable_now === false) {
        notes.push(`${row.label} on ${row.unit_part_number ?? part}: no open work order can verify it yet`);
      }
      if (row.dropped_links && row.dropped_links.length > 0) {
        const names = row.dropped_links.map(link =>
          link === 'eco_id' ? 'ECO' : link === 'document_id' ? 'document' : link
        );
        notes.push(`${row.label}: ${names.join(' and ')} not carried`);
      }
      if (row.ambiguous_bom_line) {
        notes.push(`${row.label}: the BOM lists ${part} on several lines, so no find # was recorded`);
      }
    }
  }
  const createdText = created.length
    ? `${source.label} carried to ${created.map(row => `${row.component_part_number ?? row.component_part_id} (${row.label})`).join(', ')}`
    : `Nothing carried from ${source.label}`;
  if (notes.length === 0 && created.length > 0) return { type: 'success', message: createdText };
  return { type: 'warning', message: `${createdText}. ${notes.join('; ')}.` };
}

interface TargetState {
  /** null while loading; [] when the part is used nowhere. */
  units: CarryUnitOption[] | null;
  error: boolean;
}

interface CarryToSameAsDialogProps {
  open: boolean;
  entry: PartChangeEntryDetail;
  /** The source member (the component when grouped, else the part) and its group's members. */
  memberPartId: number;
  members: PartSameAsMember[];
  onClose: () => void;
  /** After the server answered 200: the source re-read (with its new `carried_to`). */
  onDone: (result: PartChangeCarryResult) => void;
}

export function CarryToSameAsDialog({ open, entry, memberPartId, members, onClose, onDone }: CarryToSameAsDialogProps) {
  const { showToast } = useToast();
  const [selected, setSelected] = useState<Record<number, boolean>>({});
  const [units, setUnits] = useState<Record<number, number | ''>>({});
  const [targets, setTargets] = useState<Record<number, TargetState>>({});
  const [reason, setReason] = useState('');
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);

  const others = useMemo(() => members.filter(member => member.part_id !== memberPartId), [members, memberPartId]);
  // The source's own unit: the entry's part when it names a component, else the entry is on the member itself.
  const sourceUnitId = entry.component_part_id ? entry.part_id : null;

  useEffect(() => {
    if (!open) return;
    setSelected({});
    setUnits({});
    setReason('');
    setConfirming(false);
    setPending(false);
  }, [open, entry.id]);

  // One where-used read per selectable member, for its unit picker.
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    const selectable = others.filter(member => !carryMemberBlock(member, entry.carried_to));
    setTargets(Object.fromEntries(selectable.map(member => [member.part_id, { units: null, error: false }])));
    selectable.forEach(member => {
      api
        .getPartWhereUsed(member.part_id)
        .then(response => {
          if (cancelled) return;
          const options = carryUnitOptions(response.used_in, sourceUnitId);
          setTargets(prev => ({ ...prev, [member.part_id]: { units: options, error: false } }));
          const usable = options.filter(option => !option.blocked);
          // Pre-select only when exactly one unit qualifies; never guess among several.
          if (usable.length === 1)
            setUnits(prev => ({ ...prev, [member.part_id]: prev[member.part_id] || usable[0].part_id }));
        })
        .catch(() => {
          if (!cancelled) setTargets(prev => ({ ...prev, [member.part_id]: { units: null, error: true } }));
        });
    });
    return () => {
      cancelled = true;
    };
  }, [open, others, entry.carried_to, sourceUnitId]);

  const chosen = others.filter(member => selected[member.part_id]);
  const trimmed = reason.trim();
  const allHaveUnits = chosen.every(member => !!units[member.part_id]);
  const canSubmit = chosen.length > 0 && allHaveUnits && !!trimmed && !pending;
  const isDirty = open && (chosen.length > 0 || trimmed !== '');
  const { confirmDiscard, markSaved } = useUnsavedChanges(isDirty);

  const requestClose = () => {
    if (pending) return;
    if (confirmDiscard()) onClose();
  };

  const submit = async () => {
    if (!canSubmit) return;
    setPending(true);
    try {
      const result = await api.carryPartChangeEntry(entry.id, {
        expected_version: entry.version,
        reason: trimmed,
        targets: chosen.map(member => ({
          component_part_id: member.part_id,
          unit_part_id: Number(units[member.part_id]),
        })),
      });
      markSaved();
      const toast = carryResultToast(result.source ?? entry, result.outcomes ?? []);
      showToast(toast.type, toast.message);
      setConfirming(false);
      onDone(result);
    } catch (err: any) {
      setConfirming(false);
      showToast('error', toDisplayString(err?.response?.data?.detail) || 'The change could not be carried.');
    } finally {
      setPending(false);
    }
  };

  if (!open) return null;

  const memberLabel = members.find(member => member.part_id === memberPartId)?.part_number ?? '';

  return (
    <Modal
      open={open}
      onClose={requestClose}
      size="2xl"
      ariaLabelledBy="carry-same-as-title"
      closeOnBackdrop={!pending}
      closeOnEscape={!pending}
    >
      <h2 id="carry-same-as-title" className="text-lg font-semibold text-white">
        Carry to same-as parts
      </h2>
      <p className="mt-1 text-sm text-slate-400">
        <span className="tabular-nums">{entry.label}</span> · {changeEntryTitle(entry)}
        {memberLabel ? ` · ${memberLabel}` : ''}
      </p>
      <p className="mt-3 border border-fd-line bg-fd-sunken px-3 py-2 text-xs text-slate-300">
        Each part you pick gets its own copy, recorded on the unit you choose and verified on that unit. Title and
        description are copied as written; the find # comes from that unit&apos;s active BOM. Nothing is revised: if a
        part needs a revision bump, use Record change on it.
      </p>
      {entry.component_part_revision_id != null && entry.component_part_id != null ? (
        // Owner Q11: the source bumped its member; a copy never does, so say so before the pick.
        <p
          className="mt-2 border border-fd-amber/40 bg-fd-amber/10 px-3 py-2 text-xs text-slate-200"
          data-testid="carry-bump-note"
        >
          {entry.label} also moved {entry.component_part_number ?? 'its part'}
          {entry.component_revision ? ` to rev ${entry.component_revision}` : ' to a new revision'}. The parts you carry
          it to stay at their own revisions: bump one through Record change if it needs one.
        </p>
      ) : null}

      <form
        className="mt-4 space-y-3"
        onSubmit={event => {
          event.preventDefault();
          if (canSubmit) setConfirming(true);
        }}
      >
        <fieldset>
          <legend className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Parts</legend>
          {others.length === 0 ? (
            <p className="mt-1 text-sm text-slate-400">The group has no other parts.</p>
          ) : (
            <ul className="mt-1 divide-y divide-fd-line border border-fd-line" data-testid="carry-targets">
              {others.map(member => {
                const block = carryMemberBlock(member, entry.carried_to);
                const state = targets[member.part_id];
                const options = state?.units ?? [];
                const usable = options.filter(option => !option.blocked);
                const noUnit = !block && state?.units !== null && state?.units !== undefined && usable.length === 0;
                const disabled = !!block || noUnit || !!state?.error;
                const checkboxId = `carry-target-${member.part_id}`;
                const unitId = `carry-unit-${member.part_id}`;
                return (
                  <li key={member.part_id} className="px-3 py-2" data-testid={`carry-target-${member.part_id}`}>
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        id={checkboxId}
                        type="checkbox"
                        className="h-3.5 w-3.5 rounded-none border-fd-line"
                        checked={!!selected[member.part_id]}
                        disabled={disabled || pending}
                        onChange={event => setSelected(prev => ({ ...prev, [member.part_id]: event.target.checked }))}
                      />
                      <label htmlFor={checkboxId} className="font-mono text-sm text-slate-200">
                        {member.part_number}
                        {member.revision ? <span className="text-slate-500"> Rev {member.revision}</span> : null}
                      </label>
                      {block && (
                        <span className="rounded-sm border border-amber-500/60 px-1 text-[10px] font-semibold uppercase tracking-wide text-amber-300">
                          {block.chip}
                        </span>
                      )}
                    </div>
                    {block && <p className="mt-0.5 pl-5 text-xs text-slate-400">{block.reason}</p>}
                    {!block && state?.error && (
                      <p className="mt-0.5 pl-5 text-xs text-red-300" role="alert">
                        Unable to load where this part is used.
                      </p>
                    )}
                    {!block && !state?.error && state?.units === null && (
                      <p className="mt-0.5 pl-5 text-xs text-slate-500" role="status">
                        Loading units…
                      </p>
                    )}
                    {noUnit && (
                      <p className="mt-0.5 pl-5 text-xs text-slate-400">
                        No unit&apos;s active BOM lists this part, so it cannot be carried here.
                      </p>
                    )}
                    {!block && usable.length > 0 && (
                      <div className="mt-1 pl-5">
                        <label htmlFor={unitId} className="text-[11px] text-slate-500">
                          Record on unit
                        </label>
                        <select
                          id={unitId}
                          className="input mt-0.5"
                          value={units[member.part_id] ?? ''}
                          disabled={pending}
                          onChange={event =>
                            setUnits(prev => ({
                              ...prev,
                              [member.part_id]: event.target.value ? Number(event.target.value) : '',
                            }))
                          }
                        >
                          <option value="">Choose a unit…</option>
                          {options.map(option => (
                            <option key={option.part_id} value={option.part_id} disabled={!!option.blocked}>
                              {option.part_number}
                              {option.revision ? ` Rev ${option.revision}` : ''}
                              {option.blocked ? ` — ${option.blocked}` : ''}
                            </option>
                          ))}
                        </select>
                        {usable.length > 1 && (
                          <p className="mt-0.5 text-xs text-slate-500">
                            Several units build this part; only the one you pick gets the copy.
                          </p>
                        )}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </fieldset>

        <FormField label="Reason" required help="Why the change applies to these parts. Recorded on each copy.">
          {field => (
            <textarea
              {...field}
              className="input"
              rows={3}
              value={reason}
              disabled={pending}
              onChange={event => setReason(event.target.value)}
            />
          )}
        </FormField>

        <div className="flex justify-end gap-2 pt-1">
          <Button variant="secondary" type="button" onClick={requestClose} disabled={pending}>
            Cancel
          </Button>
          <Button type="submit" disabled={!canSubmit}>
            Carry…
          </Button>
        </div>
      </form>

      <ConfirmDialog
        open={confirming}
        variant="info"
        title="Carry this change?"
        message={`${entry.label} will be copied to ${chosen
          .map(member => member.part_number)
          .join(', ')}. Each copy is a recorded change on its unit and needs its own verification.`}
        confirmLabel="Carry"
        pending={pending}
        onConfirm={submit}
        onCancel={() => {
          if (!pending) setConfirming(false);
        }}
      />
    </Modal>
  );
}

export default CarryToSameAsDialog;
