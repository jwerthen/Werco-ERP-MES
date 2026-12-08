/**
 * Laser nest replacement (migration 138) — the client-side vocabulary shared by the
 * replace dialog, the change-history modal, and the floor's "Rev B" chip.
 *
 * Nothing here decides anything the server decides: the next revision label, whether
 * a nest may be replaced, and how sheet descriptors are spelled are all the server's.
 * This module only labels what comes back, and works out which fields the planner
 * actually changed so the request carries only those (an ABSENT key in `values` means
 * "unchanged" on the server).
 */

import type { LaserNestReplaceValues, LaserNestRevisionReason } from '../types';

/** The revision every nest starts at. Absent (an older server) reads the same. */
export const INITIAL_NEST_REVISION = 'A';

/** The nest's revision label as displayed: trimmed, "A" when absent or blank. */
export function nestRevisionLabel(revision: string | null | undefined): string {
  const label = (revision ?? '').trim();
  return label || INITIAL_NEST_REVISION;
}

/**
 * True once a nest has been replaced at least once (its label moved past "A"). The
 * floor screens show the revision chip ONLY then, so an unrevised nest renders exactly
 * as it did before the feature.
 */
export function isRevisedNest(revision: string | null | undefined): boolean {
  return nestRevisionLabel(revision) !== INITIAL_NEST_REVISION;
}

/** The reason categories, in the order the dialog offers them, with their human labels. */
export const NEST_REPLACE_REASONS: ReadonlyArray<{ value: LaserNestRevisionReason; label: string }> = [
  { value: 'program_optimized', label: 'Program optimized' },
  { value: 'material_change', label: 'Material change' },
  { value: 'part_change', label: 'Parts added/removed' },
  { value: 'customer_revision', label: 'Customer revision' },
  { value: 'error_correction', label: 'Error correction' },
  { value: 'other', label: 'Other' },
];

/** The human label for a recorded reason; an unrecognized code renders as itself. */
export function nestReasonLabel(code: string): string {
  return NEST_REPLACE_REASONS.find(reason => reason.value === code)?.label ?? code;
}

/** The six nest fields a replacement can change, in display order. */
export const NEST_REPLACE_FIELDS = [
  'cnc_number',
  'nest_name',
  'planned_runs',
  'material',
  'thickness',
  'sheet_size',
] as const;

export type NestReplaceField = (typeof NEST_REPLACE_FIELDS)[number];

const FIELD_LABELS: Record<string, string> = {
  cnc_number: 'CNC #',
  nest_name: 'Nest name',
  planned_runs: 'Planned runs',
  material: 'Material',
  thickness: 'Thickness',
  sheet_size: 'Sheet size',
  document: 'Nest PDF',
};

/** The label for a field in a recorded `changed_fields` map; an unknown key renders as itself. */
export function nestFieldLabel(field: string): string {
  return FIELD_LABELS[field] ?? field;
}

/** A nest's current values, as the replace dialog compares against them. */
export interface NestFieldValues {
  cnc_number: string | null;
  nest_name: string;
  planned_runs: number;
  material: string | null;
  thickness: string | null;
  sheet_size: string | null;
}

/** The New column as the form holds it: every field a string (planned runs included). */
export type NestFieldForm = Record<NestReplaceField, string>;

/** Current values as form strings (null -> ''), the dialog's starting New column. */
export function nestValuesToForm(values: NestFieldValues): NestFieldForm {
  return {
    cnc_number: values.cnc_number ?? '',
    nest_name: values.nest_name ?? '',
    planned_runs: values.planned_runs != null ? String(values.planned_runs) : '',
    material: values.material ?? '',
    thickness: values.thickness ?? '',
    sheet_size: values.sheet_size ?? '',
  };
}

/** True when the form's value for `field` differs from the current value. */
export function isNestFieldChanged(field: NestReplaceField, current: NestFieldValues, form: NestFieldForm): boolean {
  const next = (form[field] ?? '').trim();
  if (field === 'planned_runs') {
    return next !== '' && Number(next) !== Number(current.planned_runs);
  }
  const before = String(current[field] ?? '').trim();
  return next !== before;
}

/**
 * ONLY the fields the planner changed, shaped for the `values` form field. A nullable
 * field cleared to blank is sent as `null` (the server clears it); an untouched field
 * is absent (the server leaves it alone). Returns `{}` when nothing changed.
 */
export function diffNestValues(current: NestFieldValues, form: NestFieldForm): LaserNestReplaceValues {
  const values: LaserNestReplaceValues = {};
  for (const field of NEST_REPLACE_FIELDS) {
    if (!isNestFieldChanged(field, current, form)) continue;
    const next = (form[field] ?? '').trim();
    if (field === 'planned_runs') {
      values.planned_runs = Number(next);
    } else if (field === 'nest_name') {
      values.nest_name = next;
    } else {
      values[field] = next === '' ? null : next;
    }
  }
  return values;
}

/**
 * Markers that pick one 409 out of the others on the replace verbs. The server's 409s
 * are prose, so the dialog matches a fixed substring rather than the whole text. Each
 * marker MIRRORS a backend message in `backend/app/services/laser_nest_revision_service.py`
 * — change both together:
 *
 *   - RUNS_STARTED_MARKER mirrors `runs_started_message` (the backend's
 *     `RUNS_STARTED_MARKER`): a partly-cut nest needs the acknowledgment.
 *   - STALE_TEMPLATE_MARKER mirrors `stale_template_message` (the backend's
 *     `STALE_TEMPLATE_MARKER`): the template's stored plan changed since it was read —
 *     the only 409 a reload can fix. Every other template 409 (no stored plan, a PDF
 *     above the caller's access, a changed chain, an apply mismatch, nothing to change…)
 *     is shown verbatim with no reload offer.
 */
export const RUNS_STARTED_MARKER = 'acknowledge_runs_started';
export const STALE_TEMPLATE_MARKER = 'was changed by someone else since you loaded it';

/** True for the 409 that asks for the partly-cut acknowledgment. */
export function isRunsStartedRefusal(status: number | undefined, detail: string): boolean {
  return status === 409 && detail.includes(RUNS_STARTED_MARKER);
}

/** True for the 409 that says the template's stored plan went stale. */
export function isStaleTemplateRefusal(status: number | undefined, detail: string): boolean {
  return status === 409 && detail.includes(STALE_TEMPLATE_MARKER);
}

/** Text folded for comparison: trimmed, whitespace collapsed, case-folded. */
function foldNestText(value: string): string {
  return value.trim().replace(/\s+/g, ' ').toLowerCase();
}

/** A plain numeric spelling as a number ("0.250" -> 0.25); anything else null. */
function plainNumber(value: string): number | null {
  const text = value.trim();
  if (!/^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(text)) return null;
  const number = Number(text);
  return Number.isFinite(number) ? number : null;
}

/**
 * True when two spellings of a nest field mean the same value: whitespace and case
 * never count, and planned runs / thickness compare numerically when both sides are
 * plain numbers (0.25 == 0.250). The dialog uses it so an extracted re-spelling never
 * displaces the stored spelling, and to tell which fields the planner left alone.
 */
export function nestValuesEquivalent(field: NestReplaceField, a: string, b: string): boolean {
  if (field === 'planned_runs' || field === 'thickness') {
    const left = plainNumber(a);
    const right = plainNumber(b);
    if (left !== null && right !== null) return left === right;
  }
  return foldNestText(a) === foldNestText(b);
}

/** A recorded old/new value as text: blank / null shows as an em dash. */
export function formatNestFieldValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'string') return value.trim() === '' ? '—' : value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}
