/**
 * Replace a laser nest with a new nest PDF, recording what changed and why
 * (migration 138). One dialog, two subjects:
 *
 *   - a WORK-ORDER nest — `POST /laser-nests/{id}/replace`;
 *   - a nest inside a TEMPLATE's stored plan — `POST /work-order-templates/{id}/nests/{key}/replace`.
 *
 * The planner picks the new PDF; the dialog runs the existing stateless
 * `POST /laser-nests/extract` on it (with `filename_is_cnc_hint=false`, so the CNC # is read
 * from the sheet only, never guessed from the file name) and lays the read values beside the current ones
 * ("Current" vs "New"). A value the extraction could not read leaves the New value
 * as it was (the current one, until edited); every New value stays editable, and a row whose New differs from its
 * Current is highlighted. ONLY those changed fields go into `values` — an absent key
 * means "unchanged" on the server, so a field the planner never touched can never be
 * overwritten by a re-spelling.
 *
 * SERVER-GATED, THEREFORE NON-OPTIMISTIC. Nothing is painted before the server answers:
 * `pending` holds the spinner and refuses dismissal, and a refusal's `detail` is shown
 * verbatim. Two refusals get extra handling:
 *
 *   - a partly-cut work-order nest needs an explicit acknowledgment. The checkbox shows
 *     up front when the page already knows runs were recorded or the operation is in
 *     progress, and also when the server answers the 409 for a reason the page could
 *     not see (labor recorded against the operation);
 *   - a template whose stored plan changed since it was read answers 409 (compare-and-
 *     swap on `plan_captured_at`, recognized by `STALE_TEMPLATE_MARKER`); only that 409
 *     offers a reload. The reload refreshes the Current column, KEEPS every field the
 *     planner edited (typed, or read from the new PDF), and re-bases every field the
 *     planner left alone onto the fresh value — so it is never sent, and someone else's
 *     change to it is never silently reverted.
 *
 * EXTRACTION NEVER OVERRIDES THE PLANNER. It skips a field the planner already typed in,
 * leaves a field alone when the PDF read nothing, and takes a read value only when it
 * differs in meaning from what the form holds (whitespace / case never count; runs and
 * thickness compare as numbers) — so a re-spelling like `0.25` for `0.250` never shows
 * up as a change.
 */

import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { ArrowPathIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { Button, FormField, LoadingButton, Modal, useToast } from '../ui';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { apiErrorStatus } from '../../utils/apiError';
import { serverErrorDetail } from '../workorders/copyPlanSkips';
import {
  NEST_REPLACE_FIELDS,
  NEST_REPLACE_REASONS,
  diffNestValues,
  isNestFieldChanged,
  isRunsStartedRefusal,
  isStaleTemplateRefusal,
  nestFieldLabel,
  nestRevisionLabel,
  nestValuesEquivalent,
  nestValuesToForm,
  type NestFieldForm,
  type NestFieldValues,
  type NestReplaceField,
} from '../../utils/nestRevision';
import {
  NEST_CHANGE_NOTES_MAX_LENGTH,
  laserNestReplaceSchema,
  type LaserNestReplaceFormData,
  type LaserNestReplaceFormInput,
} from '../../validation/laserNestReplace';
import {
  diffNestParts,
  nestPartsDiffIsEmpty,
  nestPartsDiffLineText,
  type NestPartsDiffLine,
} from '../../utils/nestPartsDiff';
import type { NestPartsTablePreview } from '../../types/nestParts';
import type {
  LaserNestReplaceResult,
  LaserNestRevision,
  LaserNestRevisionReason,
  TemplateNestReplaceResult,
} from '../../types';

/** The nest as it stands now — the Current column. */
export interface ReplaceNestCurrent extends NestFieldValues {
  revision?: string | null;
  has_document?: boolean;
  document_file_name?: string | null;
  /**
   * The nest's current parts lines, when the caller already has them (e.g. a template's stored
   * plan). A work-order nest's are read by the dialog itself. Absent = unknown.
   */
  parts?: NestPartsDiffLine[] | null;
}

export type ReplaceNestTarget =
  | {
      kind: 'work_order';
      laserNestId: number;
      nest: ReplaceNestCurrent;
      /** Runs already recorded on the nest. */
      completedRuns: number;
      /** The nest operation's status ('in_progress' means it was started). */
      operationStatus?: string | null;
    }
  | {
      kind: 'template';
      templateId: number;
      templateName: string;
      nestKey: number;
      nest: ReplaceNestCurrent;
      /** The stored plan's last change, as last read — sent as the compare-and-swap guard. */
      planCapturedAt: string | null;
      /** False for a legacy template whose plan is not stored yet: it gets no guard. */
      planStored: boolean;
    };

export type ReplaceNestOutcome =
  | { kind: 'work_order'; result: LaserNestReplaceResult }
  | { kind: 'template'; result: TemplateNestReplaceResult };

export interface ReplaceNestDialogProps {
  /** `null` while closed. */
  target: ReplaceNestTarget | null;
  onClose: () => void;
  /** After a successful replace (the dialog has already shown the toast). The caller closes and re-reads. */
  onReplaced: (outcome: ReplaceNestOutcome) => void;
  /** Template mode: re-read the template's nests after a stale-plan 409 (keeps the dialog open). */
  onReloadRequested?: () => void | Promise<void>;
}

const EMPTY_FORM: LaserNestReplaceFormInput = {
  cnc_number: '',
  nest_name: '',
  planned_runs: '',
  material: '',
  thickness: '',
  sheet_size: '',
  reason_code: '',
  change_notes: '',
};

/** The display name for a nest: its CNC number, else its name. */
export function replaceNestLabel(nest: { cnc_number?: string | null; nest_name?: string | null }): string {
  return nest.cnc_number ? `CNC# ${nest.cnc_number}` : nest.nest_name || 'nest';
}

/** The toast after a replace: success, or a `warning` carrying the server's warnings. */
export function replaceOutcomeToast(
  revision: LaserNestRevision,
  warnings: string[],
  tieReviewNeeded: boolean
): { type: 'success' | 'warning'; message: string } {
  const headline = `Nest ${revision.nest_label} replaced: Rev ${revision.previous_revision_label} → Rev ${revision.revision_label}.`;
  const notes = warnings.filter(text => text.trim() !== '');
  if (tieReviewNeeded && notes.length === 0) {
    notes.push('The sheet changed while this nest has a material tie. The tie was not changed — review it.');
  }
  if (notes.length === 0) return { type: 'success', message: headline };
  return { type: 'warning', message: `${headline} ${notes.join(' ')}` };
}

function isPdfFile(file: File): boolean {
  return file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf');
}

function displayValue(value: string | number | null | undefined): string {
  if (value === null || value === undefined) return '—';
  const text = String(value).trim();
  return text === '' ? '—' : text;
}

export default function ReplaceNestDialog({ target, onClose, onReplaced, onReloadRequested }: ReplaceNestDialogProps) {
  const { showToast } = useToast();
  const titleId = useId();
  const fieldIdBase = useId();
  const fileId = `${fieldIdBase}-file`;
  const ackId = `${fieldIdBase}-ack`;

  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [extracting, setExtracting] = useState(false);
  const [extractionNote, setExtractionNote] = useState<string | null>(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [serverRequiresAck, setServerRequiresAck] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [staleTemplate, setStaleTemplate] = useState(false);
  const [reloading, setReloading] = useState(false);
  const [pending, setPending] = useState(false);
  const extractRequestRef = useRef(0);
  // PR 6b parts diff: the new PDF's parts table (null until read / when none came back) and the
  // nest's current parts lines (null = unknown: no diff is claimed, only the new list is shown).
  const [newPartsTable, setNewPartsTable] = useState<NestPartsTablePreview | null>(null);
  const [currentParts, setCurrentParts] = useState<NestPartsDiffLine[] | null>(null);
  /** Fields the planner typed into since the dialog opened on this nest. */
  const typedRef = useRef<Set<NestReplaceField>>(new Set());
  /** The Current values the New column was last based on (for the reload re-base). */
  const baseFormRef = useRef<{ key: string; form: NestFieldForm } | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const {
    register,
    handleSubmit,
    reset,
    getValues,
    setValue,
    watch,
    formState: { errors, isDirty: formDirty },
  } = useForm<LaserNestReplaceFormInput, unknown, LaserNestReplaceFormData>({
    resolver: zodResolver(laserNestReplaceSchema),
    defaultValues: EMPTY_FORM,
  });

  // Reset ONLY when the dialog opens on a different nest — not when a template reload
  // hands it a fresher `planCapturedAt` / Current column, which must keep the edits.
  const targetKey =
    target === null
      ? null
      : target.kind === 'work_order'
        ? `wo-${target.laserNestId}`
        : `tpl-${target.templateId}-${target.nestKey}`;
  const currentRef = useRef<ReplaceNestCurrent | null>(null);
  currentRef.current = target?.nest ?? null;

  useEffect(() => {
    extractRequestRef.current += 1;
    const current = currentRef.current;
    if (targetKey === null || current === null) {
      baseFormRef.current = null;
      return;
    }
    const baseForm = nestValuesToForm(current);
    reset({ ...baseForm, reason_code: '', change_notes: '' });
    typedRef.current = new Set();
    baseFormRef.current = { key: targetKey, form: baseForm };
    setFile(null);
    setFileError(null);
    setExtracting(false);
    setExtractionNote(null);
    setAcknowledged(false);
    setServerRequiresAck(false);
    setSubmitError(null);
    setStaleTemplate(false);
    setPending(false);
    setNewPartsTable(null);
    setCurrentParts(current.parts ?? null);
    if (fileInputRef.current) fileInputRef.current.value = '';
  }, [targetKey, reset]);

  // A work-order nest's current parts, read once per nest. Degradable: on any failure the dialog
  // shows the new PDF's parts without claiming a difference.
  const workOrderNestId = target?.kind === 'work_order' ? target.laserNestId : null;
  useEffect(() => {
    if (workOrderNestId == null) return;
    let cancelled = false;
    api
      .getLaserNestParts(workOrderNestId)
      .then(rows => {
        if (cancelled) return;
        setCurrentParts(
          rows.map(row => ({
            find_number: row.find_number ?? null,
            reference: row.reference_raw ?? null,
            label: row.part_number ?? null,
            sheet_qty: row.sheet_qty ?? null,
            total_qty: row.total_qty ?? null,
          }))
        );
      })
      .catch(() => {
        // Keep whatever the caller supplied (or unknown).
      });
    return () => {
      cancelled = true;
    };
  }, [workOrderNestId]);

  // A reload that hands the SAME nest fresher Current values re-bases every field the
  // planner left alone (not typed, still equal to the old Current) onto the new value,
  // so the request never carries — and so never reverts — a change somebody else made.
  // Declared after the reset effect, which therefore always runs first.
  const currentSignature = target ? JSON.stringify(nestValuesToForm(target.nest)) : null;
  useEffect(() => {
    const base = baseFormRef.current;
    const current = currentRef.current;
    if (targetKey === null || current === null || base === null || base.key !== targetKey) return;
    const next = nestValuesToForm(current);
    if (JSON.stringify(next) === JSON.stringify(base.form)) return;
    for (const field of NEST_REPLACE_FIELDS) {
      if (typedRef.current.has(field)) continue;
      const value = getValues(field) ?? '';
      if (!nestValuesEquivalent(field, value, base.form[field])) continue;
      setValue(field, next[field], { shouldDirty: true, shouldValidate: false });
    }
    baseFormRef.current = { key: targetKey, form: next };
  }, [targetKey, currentSignature, getValues, setValue]);

  // A reloaded template plan clears the stale refusal it answered.
  const planCapturedAt = target?.kind === 'template' ? target.planCapturedAt : null;
  useEffect(() => {
    setStaleTemplate(false);
    setSubmitError(null);
  }, [planCapturedAt]);

  const dirty = target !== null && (file !== null || formDirty);
  const { confirmDiscard, markSaved } = useUnsavedChanges(dirty);

  const current = target?.nest ?? null;
  const formValues = watch();
  const newForm: NestFieldForm = useMemo(
    () => ({
      cnc_number: formValues.cnc_number ?? '',
      nest_name: formValues.nest_name ?? '',
      planned_runs: formValues.planned_runs ?? '',
      material: formValues.material ?? '',
      thickness: formValues.thickness ?? '',
      sheet_size: formValues.sheet_size ?? '',
    }),
    [
      formValues.cnc_number,
      formValues.nest_name,
      formValues.planned_runs,
      formValues.material,
      formValues.thickness,
      formValues.sheet_size,
    ]
  );

  const currentRevision = nestRevisionLabel(current?.revision);

  const newPartLines: NestPartsDiffLine[] | null = newPartsTable
    ? newPartsTable.rows.map(row => ({
        find_number: row.find_number ?? null,
        reference: row.reference_raw,
        label: row.part_number ?? null,
        sheet_qty: row.sheet_qty,
        total_qty: row.total_qty,
      }))
    : null;
  const partsDiff = newPartLines && currentParts ? diffNestParts(currentParts, newPartLines) : null;
  const partsChanged = partsDiff !== null && !nestPartsDiffIsEmpty(partsDiff);
  const reasonCode = formValues.reason_code;
  const partlyCutKnown =
    target?.kind === 'work_order' && (target.completedRuns > 0 || target.operationStatus === 'in_progress');
  const ackRequired = target?.kind === 'work_order' && (partlyCutKnown || serverRequiresAck);

  const close = useCallback(() => {
    if (pending) return;
    if (!confirmDiscard()) return;
    onClose();
  }, [pending, confirmDiscard, onClose]);

  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const chosen = event.target.files?.[0] ?? null;
    const request = extractRequestRef.current + 1;
    extractRequestRef.current = request;
    setExtractionNote(null);
    setFileError(null);
    setNewPartsTable(null);
    if (!chosen) {
      setFile(null);
      setExtracting(false);
      return;
    }
    if (!isPdfFile(chosen)) {
      setFile(null);
      setExtracting(false);
      setFileError('The replacement nest must be a PDF.');
      event.target.value = '';
      return;
    }
    setFile(chosen);
    if (!currentRef.current) return;
    setExtracting(true);
    try {
      // The CNC # comes from the sheet or not at all: a replacement PDF's name often carries a
      // revision suffix ("VRF-100-D.pdf"), which must never become the nest's CNC number.
      const extraction = await api.extractLaserNestFromPdf(chosen, { filenameIsCncHint: false });
      if (request !== extractRequestRef.current) return;
      const read: Partial<Record<NestReplaceField, string>> = {
        cnc_number: extraction.cnc_number ?? undefined,
        material: extraction.material ?? undefined,
        thickness: extraction.thickness ?? undefined,
        sheet_size: extraction.sheet_size ?? undefined,
        planned_runs: extraction.planned_runs != null ? String(extraction.planned_runs) : undefined,
      };
      for (const field of ['cnc_number', 'material', 'thickness', 'sheet_size', 'planned_runs'] as const) {
        // Never over a value the planner typed; nothing read -> the form keeps what it holds.
        if (typedRef.current.has(field)) continue;
        const value = read[field]?.trim();
        if (!value) continue;
        // A re-spelling of what the form already holds is not a change: keep that spelling.
        if (nestValuesEquivalent(field, value, getValues(field) ?? '')) continue;
        setValue(field, value, { shouldDirty: true, shouldValidate: false });
      }
      if (extraction.warning) setExtractionNote(extraction.warning);
      setNewPartsTable(extraction.parts_table ?? null);
    } catch {
      if (request !== extractRequestRef.current) return;
      setExtractionNote(
        'Could not read values from this PDF. The New column keeps the current values — edit any that changed.'
      );
    } finally {
      if (request === extractRequestRef.current) setExtracting(false);
    }
  };

  const submitValid = async (data: LaserNestReplaceFormData) => {
    if (!target || pending) return;
    if (!file) {
      setFileError('Choose the new nest PDF.');
      return;
    }
    if (ackRequired && !acknowledged) return;
    const values = diffNestValues(target.nest, {
      cnc_number: data.cnc_number,
      nest_name: data.nest_name,
      planned_runs: data.planned_runs,
      material: data.material,
      thickness: data.thickness,
      sheet_size: data.sheet_size,
    });
    const reason = data.reason_code as LaserNestRevisionReason;
    setPending(true);
    setSubmitError(null);
    setStaleTemplate(false);
    try {
      let outcome: ReplaceNestOutcome;
      if (target.kind === 'work_order') {
        const result = await api.replaceLaserNest(target.laserNestId, {
          file,
          reason_code: reason,
          change_notes: data.change_notes,
          acknowledge_runs_started: ackRequired && acknowledged,
          values,
        });
        outcome = { kind: 'work_order', result };
      } else {
        const result = await api.replaceWorkOrderTemplateNest(target.templateId, target.nestKey, {
          file,
          reason_code: reason,
          change_notes: data.change_notes,
          values,
          // The compare-and-swap guard only for a STORED plan (a legacy template has none to match).
          expected_plan_captured_at: target.planStored ? target.planCapturedAt : null,
        });
        outcome = { kind: 'template', result };
      }
      const toast = replaceOutcomeToast(
        outcome.result.revision,
        outcome.result.warnings ?? [],
        outcome.result.tie_review_needed
      );
      showToast(toast.type, toast.message);
      markSaved();
      setPending(false);
      onReplaced(outcome);
    } catch (err) {
      const status = apiErrorStatus(err);
      const detail = serverErrorDetail(err, 'Failed to replace this nest.');
      setSubmitError(detail);
      if (target.kind === 'work_order' && isRunsStartedRefusal(status, detail)) setServerRequiresAck(true);
      // Only the stale-plan 409 is fixed by a reload; every other refusal is shown as-is.
      if (target.kind === 'template' && isStaleTemplateRefusal(status, detail)) setStaleTemplate(true);
      setPending(false);
    }
  };

  const onSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    if (!file) setFileError('Choose the new nest PDF.');
    void handleSubmit(submitValid)(event);
  };

  const reloadTemplate = async () => {
    if (!onReloadRequested || reloading) return;
    setReloading(true);
    try {
      await onReloadRequested();
    } finally {
      setReloading(false);
    }
  };

  const ackText = (() => {
    if (target?.kind !== 'work_order') return '';
    const planned = target.nest.planned_runs;
    if (target.completedRuns > 0) {
      return `${target.completedRuns} of ${planned} runs were already cut on Rev ${currentRevision}; the rest will run on the new revision.`;
    }
    return `Work has already started on this nest on Rev ${currentRevision} (${target.completedRuns} of ${planned} runs recorded); the rest will run on the new revision.`;
  })();

  const currentPdf = current ? current.document_file_name || (current.has_document ? 'PDF attached' : 'No PDF') : '—';
  const nestLabel = current ? replaceNestLabel(current) : '';
  const busy = pending || reloading;

  return (
    <Modal
      open={target !== null}
      onClose={close}
      size="3xl"
      padded={false}
      scroll={false}
      closeOnBackdrop={!pending}
      closeOnEscape={!pending}
      ariaLabelledBy={titleId}
    >
      {target && current && (
        <form onSubmit={onSubmit} noValidate>
          <div className="modal-header">
            <div>
              <h3 id={titleId} className="text-lg font-semibold">
                Replace nest {nestLabel}
              </h3>
              <p className="mt-0.5 text-sm text-fd-mute">
                {target.kind === 'work_order'
                  ? `Currently Rev ${currentRevision} · ${target.completedRuns}/${current.planned_runs} runs cut`
                  : `In template “${target.templateName}” · currently Rev ${currentRevision}. Work orders already made from it are not changed.`}
              </p>
            </div>
          </div>

          <div className="modal-body max-h-[70vh] space-y-4 overflow-y-auto">
            <p className="rounded-sm border border-fd-line bg-fd-sunken/40 px-3 py-2 text-xs text-slate-400">
              The nest moves to the next revision label and the new PDF becomes its drawing. The old PDF is never
              changed and stays on the nest’s change record. Only the values you change below are updated.
            </p>

            <div className="overflow-x-auto">
              <table className="w-full min-w-[34rem] table-fixed text-left text-sm">
                <caption className="sr-only">Current nest values and the new values to save</caption>
                <thead>
                  <tr className="border-b border-fd-line text-xs uppercase tracking-wide text-fd-mute">
                    <th scope="col" className="w-32 py-1.5 pr-2 font-medium">
                      Field
                    </th>
                    <th scope="col" className="py-1.5 pr-2 font-medium">
                      Current
                    </th>
                    <th scope="col" className="py-1.5 font-medium">
                      New
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-fd-line/60">
                  <tr
                    data-testid="replace-nest-row-document"
                    data-changed={file !== null ? 'true' : 'false'}
                    className={file !== null ? 'bg-fd-amber/10' : ''}
                  >
                    <th scope="row" className="py-2 pr-2 align-top font-medium text-fd-body">
                      <label htmlFor={fileId}>
                        {nestFieldLabel('document')}
                        <span aria-hidden="true" className="ml-0.5 text-fd-red">
                          *
                        </span>
                        <span className="sr-only"> (required)</span>
                      </label>
                    </th>
                    <td className="break-all py-2 pr-2 align-top text-fd-mute">{currentPdf}</td>
                    <td className="py-2 align-top">
                      <input
                        ref={fileInputRef}
                        id={fileId}
                        type="file"
                        accept="application/pdf,.pdf"
                        onChange={handleFileChange}
                        disabled={busy}
                        aria-required
                        aria-invalid={fileError ? true : undefined}
                        aria-describedby={fileError ? `${fileId}-error` : undefined}
                        className="block w-full text-xs text-fd-body file:mr-2 file:rounded-sm file:border file:border-fd-line file:bg-fd-panel file:px-2 file:py-1 file:text-xs file:text-fd-ink"
                      />
                      {extracting && (
                        <p role="status" className="mt-1 text-xs text-fd-mute">
                          Reading the PDF…
                        </p>
                      )}
                      {fileError && (
                        <p id={`${fileId}-error`} role="alert" className="mt-1 text-xs text-fd-red">
                          {fileError}
                        </p>
                      )}
                    </td>
                  </tr>
                  {NEST_REPLACE_FIELDS.map(field => {
                    const inputId = `${fieldIdBase}-${field}`;
                    const changed = isNestFieldChanged(field, current, newForm);
                    const error = errors[field]?.message;
                    const registered = register(field);
                    return (
                      <tr
                        key={field}
                        data-testid={`replace-nest-row-${field}`}
                        data-changed={changed ? 'true' : 'false'}
                        className={changed ? 'bg-fd-amber/10' : ''}
                      >
                        <th scope="row" className="py-2 pr-2 align-top font-medium text-fd-body">
                          <label htmlFor={inputId}>{nestFieldLabel(field)}</label>
                          {changed && (
                            <span className="ml-1.5 rounded-sm bg-fd-amber/20 px-1 text-[10px] font-semibold uppercase text-fd-amber">
                              Changed
                            </span>
                          )}
                        </th>
                        <td className="break-words py-2 pr-2 align-top font-mono text-fd-mute">
                          {displayValue(current[field])}
                        </td>
                        <td className="py-2 align-top">
                          <input
                            id={inputId}
                            type="text"
                            inputMode={field === 'planned_runs' ? 'numeric' : undefined}
                            disabled={busy}
                            aria-invalid={error ? true : undefined}
                            aria-describedby={error ? `${inputId}-error` : undefined}
                            className={`${error ? 'input-error' : 'input'} !h-8 !py-0 font-mono text-sm`}
                            {...registered}
                            onChange={event => {
                              typedRef.current.add(field);
                              void registered.onChange(event);
                            }}
                          />
                          {error && (
                            <p id={`${inputId}-error`} role="alert" className="mt-1 text-xs text-fd-red">
                              {error}
                            </p>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                  <tr>
                    <th scope="row" className="py-2 pr-2 align-top font-medium text-fd-body">
                      Revision
                    </th>
                    <td className="py-2 pr-2 align-top font-mono text-fd-mute">Rev {currentRevision}</td>
                    <td className="py-2 align-top text-xs text-fd-mute">The next revision, assigned on save</td>
                  </tr>
                </tbody>
              </table>
            </div>

            {extractionNote && (
              <p data-testid="replace-nest-extraction-note" className="text-xs text-fd-amber">
                {extractionNote}
              </p>
            )}

            {newPartsTable && (
              <section
                aria-labelledby={`${fieldIdBase}-parts-title`}
                data-testid="replace-nest-parts"
                className="rounded-sm border border-fd-line px-3 py-2"
              >
                <h4 id={`${fieldIdBase}-parts-title`} className="text-xs font-semibold uppercase tracking-wide text-fd-mute">
                  Parts
                </h4>
                {newPartLines && newPartLines.length === 0 ? (
                  <p className="mt-1 text-xs text-fd-mute">
                    {newPartsTable.text_found
                      ? 'No parts table was found in the new PDF.'
                      : 'The new PDF has no text layer, so its parts table cannot be read.'}
                  </p>
                ) : partsDiff === null ? (
                  <p className="mt-1 text-xs text-fd-mute" data-testid="replace-nest-parts-new-only">
                    The new PDF lists {newPartLines?.length ?? 0} {newPartLines?.length === 1 ? 'part' : 'parts'}. The
                    nest&apos;s current parts could not be read, so no difference is shown.
                  </p>
                ) : !partsChanged ? (
                  <p className="mt-1 text-xs text-fd-mute" data-testid="replace-nest-parts-same">
                    Same parts and quantities as the current nest.
                  </p>
                ) : (
                  <ul className="mt-1 space-y-0.5 text-xs" data-testid="replace-nest-parts-diff">
                    {partsDiff.added.map(line => (
                      <li key={`a-${nestPartsDiffLineText(line)}`} className="text-fd-green">
                        Added {nestPartsDiffLineText(line)}
                        {line.sheet_qty != null ? ` · ${line.sheet_qty} this nest` : ''}
                      </li>
                    ))}
                    {partsDiff.removed.map(line => (
                      <li key={`r-${nestPartsDiffLineText(line)}`} className="text-fd-red">
                        Removed {nestPartsDiffLineText(line)}
                      </li>
                    ))}
                    {partsDiff.changed.map(change => (
                      <li key={`c-${change.key}`} className="text-fd-amber">
                        Qty changed {nestPartsDiffLineText(change.after)}: {change.before.sheet_qty ?? '—'} →{' '}
                        {change.after.sheet_qty ?? '—'} this nest
                        {(change.before.total_qty ?? null) !== (change.after.total_qty ?? null)
                          ? `, job total ${change.before.total_qty ?? '—'} → ${change.after.total_qty ?? '—'}`
                          : ''}
                      </li>
                    ))}
                  </ul>
                )}
                {partsChanged && reasonCode !== 'part_change' && (
                  <p className="mt-1 text-xs text-fd-amber" data-testid="replace-nest-parts-reason-hint">
                    The parts changed — the reason &ldquo;Parts added/removed&rdquo; may fit better.
                  </p>
                )}
                <p className="mt-1 text-[11px] text-fd-faint">
                  Replacing clears the nest&apos;s part links and proposes them again from the new PDF; confirmed links
                  stay on the nest&apos;s record.
                </p>
              </section>
            )}

            <div className="grid gap-4 sm:grid-cols-3">
              <FormField label="Reason" required error={errors.reason_code?.message} className="sm:col-span-1">
                {field => (
                  <select {...field} disabled={busy} className="input" {...register('reason_code')}>
                    <option value="">Choose a reason…</option>
                    {NEST_REPLACE_REASONS.map(reason => (
                      <option key={reason.value} value={reason.value}>
                        {reason.label}
                      </option>
                    ))}
                  </select>
                )}
              </FormField>
              <FormField
                label="What changed"
                required
                error={errors.change_notes?.message}
                help={`Kept on the nest’s change record (max ${NEST_CHANGE_NOTES_MAX_LENGTH.toLocaleString()} characters).`}
                className="sm:col-span-2"
              >
                {field => (
                  <textarea
                    {...field}
                    rows={3}
                    maxLength={NEST_CHANGE_NOTES_MAX_LENGTH}
                    disabled={busy}
                    className="input"
                    {...register('change_notes')}
                  />
                )}
              </FormField>
            </div>

            {ackRequired && (
              <div className="rounded-sm border border-fd-amber/50 bg-fd-amber/10 px-3 py-2">
                <div className="flex items-start gap-2">
                  <input
                    id={ackId}
                    type="checkbox"
                    checked={acknowledged}
                    onChange={event => setAcknowledged(event.target.checked)}
                    disabled={busy}
                    aria-required
                    className="mt-0.5 h-4 w-4 shrink-0"
                  />
                  <label htmlFor={ackId} className="text-sm text-fd-body">
                    {ackText}
                  </label>
                </div>
                <p className="mt-1 pl-6 text-xs text-fd-mute">
                  Required: confirm to replace a nest that was already cut.
                </p>
              </div>
            )}

            {submitError && (
              <div
                role="alert"
                data-testid="replace-nest-error"
                className="rounded-sm border border-red-500/60 bg-red-500/10 px-4 py-3 text-sm font-semibold text-red-300"
              >
                <p className="whitespace-pre-wrap break-words">{submitError}</p>
                {staleTemplate && onReloadRequested && (
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={reloadTemplate}
                    disabled={busy}
                    className="mt-2 inline-flex items-center gap-1"
                  >
                    <ArrowPathIcon className="h-4 w-4" aria-hidden="true" />
                    {reloading ? 'Reloading…' : 'Reload template'}
                  </Button>
                )}
              </div>
            )}
          </div>

          <div className="modal-footer">
            <Button type="button" variant="secondary" onClick={close} disabled={pending}>
              Cancel
            </Button>
            <LoadingButton
              type="submit"
              loading={pending}
              loadingText="Replacing…"
              disabled={extracting || reloading || (ackRequired && !acknowledged)}
            >
              Replace nest
            </LoadingButton>
          </div>
        </form>
      )}
    </Modal>
  );
}
