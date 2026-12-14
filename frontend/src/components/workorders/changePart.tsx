/**
 * Shared pieces of the "change a work order's part" flow — used by the single
 * dialog on the work-order detail page (`ChangeWorkOrderPartModal`) and the
 * bulk dialog on the work-order list (`BulkChangePartModal`).
 *
 * Both talk to the same two routes (`POST /work-orders/{id}/change-part` and
 * `POST /work-orders/bulk-change-part`), so the candidate list, the picker, the
 * form fields, the warning list and the error parsing live here once: two
 * renderings of the same server answer would drift.
 *
 * Server-GATED, therefore NON-optimistic: the routes are ADMIN / MANAGER only,
 * refuse API tokens, and refuse any work order with recorded work, a material
 * tie, an inventory movement, a laser nest, or a status past RELEASED. The
 * client never decides eligibility; it only renders what the dry run says.
 *
 * Record correction: an Admin may send `correct_recorded_work: true` (the
 * checkbox below, never shown to a Manager), which turns recorded work, ties,
 * stock movements and IN_PROGRESS from blockers into a `recorded_work_kept`
 * warning. It never rebuilds steps, so checking it clears and disables rebuild.
 */

import React, { useEffect, useMemo, useState } from 'react';
import api from '../../services/api';
import { ComboBox, ComboBoxOption, FormField } from '../ui';
import { toDisplayString } from '../../utils/apiError';
import type { Part, WorkOrderBulkChangePartResult, WorkOrderChangePartWarning } from '../../types';

/** `reason` is 1-500 characters after trimming on the server. */
export const CHANGE_PART_REASON_MAX = 500;
/** `work_order_ids` is 1-500 on the bulk route. */
export const BULK_CHANGE_PART_MAX = 500;

/**
 * The record-correction flag as it goes on the wire: present (and `true`) only
 * when the Admin ticked it, so a Manager's request never carries the key at all.
 */
export function correctionFlag(correct: boolean): { correct_recorded_work?: true } {
  return correct ? { correct_recorded_work: true } : {};
}

/** The part types a work order may build — the server's `ENGINEERING_PART_TYPES`. */
const BUILDABLE_PART_TYPES: ReadonlySet<Part['part_type']> = new Set<Part['part_type']>(['manufactured', 'assembly']);

export function isBuildablePart(part: Pick<Part, 'part_type' | 'is_active'>): boolean {
  return part.is_active !== false && BUILDABLE_PART_TYPES.has(part.part_type);
}

export function partOptionLabel(part: Pick<Part, 'part_number' | 'name' | 'revision'>): string {
  const revision = part.revision ? ` rev ${part.revision}` : '';
  return part.name ? `${part.part_number}${revision} — ${part.name}` : `${part.part_number}${revision}`;
}

export interface ChangePartCandidates {
  parts: Part[];
  loading: boolean;
  error: string;
  reload: () => void;
}

/**
 * Active manufactured + assembly parts, loaded while the dialog is open.
 * `item_group: 'engineering'` is the server's own manufactured/assembly filter;
 * BOM components are excluded because a purchased component can never be the
 * part a work order builds. The client-side filter repeats the rule so a
 * stale or widened server answer can never offer a part the route would 409.
 */
export function useChangePartCandidates(open: boolean): ChangePartCandidates {
  const [parts, setParts] = useState<Part[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError('');
    api
      .getParts({ item_group: 'engineering', active_only: true, include_bom_components: false })
      .then(loaded => {
        if (cancelled) return;
        setParts(loaded.filter(isBuildablePart));
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(changePartErrorText(err, 'Could not load parts'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, attempt]);

  return { parts, loading, error, reload: () => setAttempt(n => n + 1) };
}

/** A parsed refusal from either change-part route. */
export interface ChangePartError {
  message: string;
  /** Single route, ineligible work order: `detail.blockers`. */
  blockers: string[];
  /** Bulk real run, some work order blocked: `detail.results`. */
  results: WorkOrderBulkChangePartResult[] | null;
}

function responseDetail(err: unknown): unknown {
  return (err as { response?: { data?: { detail?: unknown } } } | null | undefined)?.response?.data?.detail;
}

/** Plain-text rendering of any refusal (string detail, structured detail, or a network error). */
export function changePartErrorText(err: unknown, fallback: string): string {
  return parseChangePartError(err, fallback).message;
}

export function parseChangePartError(err: unknown, fallback: string): ChangePartError {
  const detail = responseDetail(err);
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const obj = detail as { message?: unknown; blockers?: unknown; results?: unknown };
    const message = typeof obj.message === 'string' && obj.message.trim() ? obj.message : fallback;
    const blockers = Array.isArray(obj.blockers) ? obj.blockers.filter((b): b is string => typeof b === 'string') : [];
    const results = Array.isArray(obj.results) ? (obj.results as WorkOrderBulkChangePartResult[]) : null;
    return { message, blockers, results };
  }
  const rendered = toDisplayString(detail);
  if (rendered.trim()) return { message: rendered, blockers: [], results: null };
  const ownMessage = (err as { message?: unknown } | null | undefined)?.message;
  if (typeof ownMessage === 'string' && ownMessage.trim()) {
    return { message: ownMessage, blockers: [], results: null };
  }
  return { message: fallback, blockers: [], results: null };
}

/** Merge warning lists, dropping exact duplicates (the same note on many rows). */
export function uniqueWarnings(...lists: WorkOrderChangePartWarning[][]): WorkOrderChangePartWarning[] {
  const seen = new Set<string>();
  const out: WorkOrderChangePartWarning[] = [];
  lists.flat().forEach(warning => {
    const key = `${warning.code}|${warning.message}`;
    if (seen.has(key)) return;
    seen.add(key);
    out.push(warning);
  });
  return out;
}

/** Amber list of non-blocking warnings. Renders the server's `message` — never branches on `code`. */
export function PartChangeWarningList({
  warnings,
  testId,
}: {
  warnings: WorkOrderChangePartWarning[];
  testId?: string;
}) {
  if (warnings.length === 0) return null;
  return (
    <div
      data-testid={testId}
      className="rounded-sm border border-amber-500/50 bg-amber-500/10 px-3 py-2 text-sm text-amber-200"
    >
      <p className="font-semibold">Check before you change it (does not block):</p>
      <ul className="mt-1 list-disc space-y-0.5 pl-5">
        {warnings.map(warning => (
          <li key={`${warning.code}|${warning.message}`}>{warning.message}</li>
        ))}
      </ul>
    </div>
  );
}

/** Red refusal panel: the server's message plus any blockers, verbatim. */
export function PartChangeErrorPanel({ error, testId }: { error: ChangePartError; testId?: string }) {
  return (
    <div
      role="alert"
      data-testid={testId}
      className="rounded-sm border border-red-500/60 bg-red-500/10 px-4 py-3 text-sm text-red-300"
    >
      <p className="font-semibold">{error.message}</p>
      {error.blockers.length > 0 && (
        <ul className="mt-1 list-disc space-y-0.5 pl-5">
          {error.blockers.map(blocker => (
            <li key={blocker}>{blocker}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export interface ChangePartFieldsProps {
  candidates: ChangePartCandidates;
  /** The single work order's current part — offered as a non-selectable fact, never as an option. */
  currentPartId?: number | null;
  partId: string;
  onPartChange: (value: string) => void;
  reason: string;
  onReasonChange: (value: string) => void;
  rebuild: boolean;
  onRebuildChange: (value: boolean) => void;
  disabled?: boolean;
  /** Shown in the rebuild note: "this work order" vs "each work order". */
  plural?: boolean;
  /**
   * The record-correction checkbox. Omit it (Manager, or any non-Admin) and the
   * checkbox is not rendered at all.
   */
  correction?: {
    checked: boolean;
    onChange: (value: boolean) => void;
    /** Pre-checked and not uncheckable (an in-progress job can only be corrected). */
    locked?: boolean;
  };
}

/** Part picker + required reason + rebuild checkbox. */
export function ChangePartFields({
  candidates,
  currentPartId,
  partId,
  onPartChange,
  reason,
  onReasonChange,
  rebuild,
  onRebuildChange,
  disabled = false,
  plural = false,
  correction,
}: ChangePartFieldsProps) {
  const correcting = correction?.checked === true;
  const options = useMemo<ComboBoxOption[]>(
    () =>
      candidates.parts
        // The current part is never an option: the server refuses "same part"
        // 409, and offering it only invites that refusal.
        .filter(part => part.id !== currentPartId)
        .map(part => ({
          value: String(part.id),
          label: partOptionLabel(part),
          hint: part.part_type === 'assembly' ? 'assembly' : undefined,
        })),
    [candidates.parts, currentPartId]
  );
  const reasonTrimmed = reason.trim();
  const target = plural ? 'each work order' : 'this work order';

  return (
    <div className="space-y-4">
      <FormField
        label="New part"
        required
        help={
          candidates.loading
            ? 'Loading active manufactured and assembly parts…'
            : 'Active manufactured and assembly parts only.'
        }
      >
        {field => (
          <ComboBox
            id={field.id}
            ariaDescribedBy={field['aria-describedby']}
            options={options}
            value={partId}
            onChange={onPartChange}
            placeholder="Search part number or name…"
            disabled={disabled || candidates.loading}
            className="input"
          />
        )}
      </FormField>
      {candidates.error && (
        <div role="alert" className="flex items-center gap-3 text-sm text-red-300">
          <span>{candidates.error}</span>
          <button
            type="button"
            className="text-xs font-medium text-fd-blue hover:underline"
            onClick={candidates.reload}
          >
            Retry
          </button>
        </div>
      )}

      <FormField
        label="Reason"
        required
        help={`Recorded on the audit trail of ${target}. ${reasonTrimmed.length}/${CHANGE_PART_REASON_MAX}`}
      >
        {field => (
          <textarea
            {...field}
            className="input min-h-[4.5rem]"
            maxLength={CHANGE_PART_REASON_MAX}
            disabled={disabled}
            value={reason}
            onChange={e => onReasonChange(e.target.value)}
          />
        )}
      </FormField>

      {correction && (
        <div className="rounded-sm border border-fd-line px-3 py-2">
          <label className="flex items-start gap-2 text-sm text-slate-200">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={correcting}
              disabled={disabled || correction.locked === true}
              onChange={e => {
                const next = e.target.checked;
                // A record correction keeps the steps; the server refuses rebuild with it.
                if (next) onRebuildChange(false);
                correction.onChange(next);
              }}
            />
            <span>This job has already started — correct the part number only (Admin)</span>
          </label>
          <p className="mt-1 pl-6 text-xs text-slate-400">
            Use when the floor built the new part and only the part number on the record was wrong. Every step, count
            and time entry stays as it is. Cannot rebuild steps.
            {correction.locked === true && ' This job is in progress, so it can only be corrected.'}
          </p>
        </div>
      )}

      <div>
        <label className="flex items-start gap-2 text-sm text-slate-200">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={rebuild && !correcting}
            disabled={disabled || correcting}
            onChange={e => onRebuildChange(e.target.checked)}
          />
          <span>Rebuild operations from new part routing</span>
        </label>
        <p className="mt-1 pl-6 text-xs text-slate-400">
          {correcting
            ? `A record correction keeps the operations on ${target} as they are.`
            : rebuild
              ? `The operations on ${target} are replaced with the new part's released routing.`
              : `Otherwise the existing operations on ${target} are kept as they are.`}
        </p>
      </div>
    </div>
  );
}
