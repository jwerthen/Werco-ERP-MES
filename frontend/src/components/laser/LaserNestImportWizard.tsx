import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { ExclamationTriangleIcon, LinkIcon, SparklesIcon, TrashIcon } from '@heroicons/react/24/outline';
import { Modal } from '../ui/Modal';
import { Button } from '../ui/Button';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { ComboBox, type ComboBoxOption } from '../ui/ComboBox';
import { useToast } from '../ui/Toast';
import { SheetPartPicker, sheetPartOptionLabel } from './SheetPartPicker';
import {
  LaserNestImportRow,
  LaserNestPreviewRow,
  LaserNestExtractionConfidence,
  LaserNestConfidenceField,
  LaserNestFieldConfidence,
  MaterialAllocation,
  Part,
  SheetMatchProvenance,
  SheetPartCandidate,
  SheetPartSuggestion,
  WorkCenter,
} from '../../types';
import api from '../../services/api';
import { toDisplayString } from '../../utils/apiError';
import { defaultLaserWorkCenter, sortWorkCentersForLaserDispatch } from '../../utils/laserWorkCenters';
// Shared with the Dispatch Board chip and the kiosk deduction notice, so one
// quantity never renders three ways across the feature.
import { formatTieQty } from '../../utils/materialTie';
import { isProductionPartType } from '../../utils/catalogGroups';
import { deriveSheetSpec, isSheetLikePart, thicknessInches } from '../../utils/sheetPart';
import { MAX_PLANNED_RUNS } from '../../validation/schemas';
import { useDebouncedValue } from '../../hooks/useDebouncedValue';
import type { BOM } from '../../types/engineering';
import type { NestPartCandidate, NestPartsTablePreview, NestPartUnit } from '../../types/nestParts';
import {
  AiReadTag,
  NestPartsAiReadButton,
  NestPartsSubTable,
  NestPartsToggle,
  NestPartsUnitStrip,
  acceptSuggestedParts,
  canOfferAiRead,
  isAiReadTable,
  markAiRead,
  bomLineCandidate,
  countNestParts,
  mergeRematchedParts,
  nestPartUnitLabel,
  partDecisions,
  toEditableParts,
  type EditableNestPart,
} from './nestPartsReview';

interface LaserNestImportWizardProps {
  open: boolean;
  onClose: () => void;
  /**
   * Work order the import targets: an assembly WO (a laser child WO is created
   * under it) or a laser-cutting WO (nests land on it directly). Omit for
   * STANDALONE mode — the import hits the /standalone endpoints and creates a
   * fresh released laser-cutting work order with no parent and no part.
   */
  workOrderId?: number;
  /**
   * Optional work center to assign the generated laser operations to. Passed
   * straight through to the import call; the backend applies its default when
   * omitted.
   */
  workCenterId?: number | null;
  /**
   * Called after a successful import with the id of the laser WO the nests
   * landed on (the created child / standalone WO, or the target WO itself) so
   * the parent can navigate to it; otherwise the parent refreshes.
   */
  onImported: (childWorkOrderId?: number) => void;
}

type WizardStep = 'pick' | 'review';

/** The two nest fields a tied sheet part can supply. */
type SpecField = 'thickness' | 'sheet_size';

/**
 * A spec value written by the sheet-part pull-through.
 *
 * `replaced` is kept so two things stay possible: telling the planner what the
 * extractor had read (a divergence usually means the wrong part was picked),
 * and putting it back if the tie is cleared before anyone edits the field.
 */
interface DerivedSpec {
  /** Exactly what the pull-through wrote, so a later manual edit is detectable. */
  value: string;
  /** The extractor's value it displaced; `''` when the field was empty. */
  replaced: string;
}

/**
 * Where a row's sheet tie came from. The wizard had no provenance at all before
 * suggestions existed — a `material_part_id` was, by construction, always a
 * human's pick — and every rule below turns on being able to tell them apart.
 *
 *  - `none`      — untied.
 *  - `suggested` — the server proposed a part and the picker is pre-filled with
 *    it. NOT A TIE: it is excluded from the tied count, its per-run input stays
 *    disabled, and the import payload drops its tie keys.
 *  - `cleared`   — the planner emptied the picker themselves. Untied, exactly
 *    like `none`, and equally never serialized — but it records an INTENT, and
 *    the in-flight server tie pre-fill must not overwrite it. Suggestions made
 *    "clear the pre-filled row I know is wrong" the expected first interaction,
 *    which turned a theoretical race into the ordinary one.
 *  - `accepted`  — the server proposed it and the planner CONFIRMED it in the
 *    accept dialog. Mechanically identical to a pick (same `withTie` seam, same
 *    spec pull-through, same payload); kept distinct only because it is the one
 *    thing the audit breadcrumb exists to answer — was this tie machine-proposed
 *    or human-originated? Collapsing it into `picked` would erase exactly that,
 *    and it is the row someone reads when asking why the wrong lot was depleted.
 *  - `picked`    — the planner chose it themselves, per row or package-wide.
 *  - `prefilled` — carried over from the tie the nest already carries on a
 *    re-import.
 *
 * `accepted` / `picked` / `prefilled` are all COMMITTED: they count as tied,
 * enable the per-run input, and serialize their tie keys. Only `suggested` is a
 * proposal, and only `none` is untied.
 */
type TieSource = 'none' | 'cleared' | 'suggested' | 'accepted' | 'picked' | 'prefilled';

/**
 * `TieSource` as the import audit row records it — the closed vocabulary the
 * server accepts (`_SHEET_MATCH_PROVENANCE_VALUES` in work_orders.py).
 *
 * Only COMMITTED ties appear: an untied row and an unconfirmed suggestion both
 * serialize no tie, so recording a provenance for them would describe a decision
 * that was never made.
 */
const PROVENANCE_BY_TIE_SOURCE: Partial<Record<TieSource, string>> = {
  accepted: 'auto',
  picked: 'planner',
  prefilled: 'prefill',
};

/** Local, editable mirror of a preview row. Keeps `source_file` as the stable
 *  key the backend matches PDFs by; everything else the planner can correct.
 *  `source_pages` is carried verbatim so PDF imports can echo it back, and
 *  `edited` tracks which fields the planner has touched (clears the
 *  low-confidence highlight for that field). */
interface EditableRow {
  source_file: string;
  cnc_number: string;
  cnc_file_name: string | null;
  nest_name: string;
  planned_runs: string; // string while editing; coerced to int on import
  material: string;
  thickness: string;
  sheet_size: string;
  confidence: LaserNestExtractionConfidence | null;
  source_pages: number[] | null;
  field_confidence: LaserNestFieldConfidence | null;
  warning: string | null;
  edited: Partial<Record<LaserNestConfidenceField, boolean>>;
  /** Per-nest WC override; null = follow the package-level pick / auto-detect. */
  work_center_id: number | null;
  /**
   * Sheet part this nest consumes; null = untied. Never fuzzy-matched ON THE
   * CLIENT from the AI-read `material` / `thickness` free text — the wizard
   * renders a server-computed field, it never guesses — and a non-null value
   * here is only a real tie once `tie_source` says a human stood behind it.
   */
  material_part_id: number | null;
  /** Sheets per completed run. String while editing, mirroring `planned_runs`. */
  qty_per_run: string;
  /** Spec fields currently sourced from the tied sheet part (see `DerivedSpec`). */
  derived: Partial<Record<SpecField, DerivedSpec>>;
  /** See `TieSource`. The difference between a proposal and a commitment. */
  tie_source: TieSource;
  /** The server's suggestion for this nest, verbatim; null when it sent none. */
  sheet_suggestion: SheetPartSuggestion | null;
  /**
   * The PDF's parts table as the server read it (PR 6), or null when there is none to review
   * (a CNC-file row, a skipped read, an older server). See `nestPartsReview.tsx`.
   */
  parts_table: NestPartsTablePreview | null;
  /** The planner's working decisions on `parts_table.rows`. */
  parts: EditableNestPart[];
  /** PR 6d: the signed AI read of a text-less PDF, sent back on import (rows land as proposals). */
  ai_read_token: string | null;
}

/**
 * ---------------------------------------------------------------------------
 * A TIE THE PRE-FILL COULD NOT CARRY IS A PER-ROW FACT, NOT A TOAST
 * ---------------------------------------------------------------------------
 * `source_file` -> how the refused tie's part reads, for every nest whose live
 * tie names a part the shop PRODUCES.
 *
 * The toast that announces the drop is gone in seconds, and the Import button
 * is several steps and a scroll away. What happens on that click is not
 * "nothing": the server CANCELS the live tie as it rebuilds the operations
 * (`build_laser_nest_child_work_order` -> `cancel_allocations_for_operations`),
 * so an affected nest imports with no material demand at all — it still runs, no
 * shortage is raised, and stock is never deducted when its operation completes.
 * That is silent, it never auto-reverses (invariant 6b), and it is the exact
 * outcome the tie feature exists to prevent.
 *
 * So the drop is carried on the ROW, where the decision is actually made: an
 * amber notice under that nest's picker, a chip in the summary strip, and a
 * confirm on the way out. Keyed by `source_file` because that is the stable key
 * the whole grid is keyed by — an index would follow the wrong row the moment a
 * nest is removed.
 *
 * It holds the LABEL, never the part id: the part must stay un-offerable, and a
 * map of ids is one hopeful `extraOptions` away from putting the bad tie back in
 * the picker.
 */
type DroppedTiesBySource = ReadonlyMap<string, string>;

/** Module-scope empty default, so a "no drops" render keeps a stable identity. */
const NO_DROPPED_TIES: DroppedTiesBySource = new Map();

/** How a refused tie names its part, from the allocation alone (the catalog
 *  never returns a produced part, so the allocation is the only source). */
function droppedTieLabel(tie: MaterialAllocation): string {
  return [tie.part_number, tie.part_name].filter(Boolean).join(' — ') || `Part ${tie.part_id}`;
}

/** Preview metadata about the uploaded package itself (bare-PDF uploads). */
interface PackageMeta {
  source_page_count: number | null;
  skipped_pages: number[];
  segmentation_warning: string | null;
}

/** One row of `GET /inventory/summary` (the endpoint is untyped in the client). */
interface InventorySummaryRow {
  part_id: number;
  total_on_hand: number;
}

/**
 * Explicit page size for the material load. `api.getMaterials` (like
 * `getParts`) falls into an unbounded `while (true)` loop pulling 500 rows at a
 * time when `limit` is omitted — a picker never needs that.
 */
const MATERIAL_OPTION_LIMIT = 500;

const CONFIDENCE_BADGE: Record<LaserNestExtractionConfidence, { label: string; className: string }> = {
  high: { label: 'High', className: 'border-fd-green/40 bg-fd-green/10 text-fd-green' },
  medium: { label: 'Med', className: 'border-fd-amber/40 bg-fd-amber/10 text-fd-amber' },
  low: { label: 'Low', className: 'border-fd-red/40 bg-fd-red/10 text-fd-red' },
};

const TH = 'px-2 py-2 text-left text-[11px] font-semibold uppercase tracking-wide text-fd-mute';
// Border/background split from the base so the low-confidence and
// sourced-from-part variants never fight the default colors on Tailwind
// specificity.
const CELL_INPUT_BASE =
  'w-full rounded-none border px-2 py-1 text-sm text-fd-ink focus:border-fd-blue focus:outline-none';
const CELL_INPUT = `${CELL_INPUT_BASE} border-fd-line bg-fd-sunken`;
const CELL_INPUT_VERIFY = `${CELL_INPUT_BASE} border-fd-amber bg-fd-amber/10`;
/** A value the tied sheet part supplied rather than the extractor. */
const CELL_INPUT_DERIVED = `${CELL_INPUT_BASE} border-fd-blue/50 bg-fd-blue/5`;

/**
 * Fixed column widths for the review grid.
 *
 * The grid is `table-fixed` over an explicit `<colgroup>` and scrolls
 * horizontally inside its container, rather than being auto-laid-out and
 * squeezed to fit. Auto layout is what made this unreadable: a `w-20` input in
 * an over-full table shrinks below its declared width, and a CNC number is the
 * field that suffers most — `04886` rendered as `0`, which is worse than
 * useless on the one value an operator keys into the machine.
 */
const COLUMN_WIDTHS = [
  '11rem', // Source (sticky) — page range / file name, confidence, warning
  '7rem', // CNC #
  '15rem', // Sheet part
  '6.5rem', // Material
  '6rem', // Thickness
  '6.5rem', // Sheet size
  '5.5rem', // Sheets/run
  '4.5rem', // Runs
  '9rem', // WC
  '3rem', // Remove
];
/** Sum of `COLUMN_WIDTHS`; the table never renders narrower than this. */
const TABLE_MIN_WIDTH = '74.5rem';

/**
 * Seed one editable row from a preview row.
 *
 * The sheet suggestion lands in the picker and NOWHERE ELSE. `derived` stays
 * empty on purpose: the thickness / sheet-size pull-through does not fire at
 * suggestion time, because that would overwrite the extractor's read of the nest
 * report on the strength of a second machine guess — two models agreeing is not
 * evidence. It fires on ACCEPT, through the same `withSheetPart` an explicit
 * pick goes through.
 */
function toEditable(row: LaserNestPreviewRow): EditableRow {
  const suggestion = row.sheet_suggestion ?? null;
  const suggestedPartId = suggestion?.auto_fill_part_id ?? null;
  return {
    source_file: row.source_file,
    cnc_number: row.cnc_number ?? '',
    cnc_file_name: row.cnc_file_name ?? null,
    nest_name: row.nest_name ?? '',
    planned_runs: String(row.planned_runs ?? 1),
    material: row.material ?? '',
    thickness: row.thickness ?? '',
    sheet_size: row.sheet_size ?? '',
    confidence: row.confidence ?? null,
    source_pages: row.source_pages ?? null,
    field_confidence: row.field_confidence ?? null,
    warning: row.warning ?? null,
    edited: {},
    work_center_id: null,
    material_part_id: suggestedPartId,
    qty_per_run: '1',
    derived: {},
    tie_source: suggestedPartId != null ? 'suggested' : 'none',
    sheet_suggestion: suggestion,
    parts_table: row.parts_table ?? null,
    parts: toEditableParts(row.parts_table),
    ai_read_token: null,
  };
}

/** The parts-table rows worth reviewing (a table the server actually read rows from). */
function hasPartsTable(row: EditableRow): boolean {
  return row.parts_table != null && row.parts_table.rows.length > 0;
}

/** A typed unit count, or null when blank / not a whole number >= 1 (blank skips the check). */
function parseUnits(text: string): number | null {
  const trimmed = text.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const value = Number(trimmed);
  return value >= 1 && value <= 9999 ? value : null;
}

/** Every unit the preview named (each nest's resolved unit and its candidates), deduped. */
function previewUnits(rows: EditableRow[]): NestPartUnit[] {
  const seen = new Map<number, NestPartUnit>();
  for (const row of rows) {
    const table = row.parts_table;
    if (!table) continue;
    for (const unit of [table.unit, ...table.unit_candidates]) {
      if (unit && !seen.has(unit.part_id)) seen.set(unit.part_id, unit);
    }
  }
  return Array.from(seen.values());
}

const workCenterLabel = (wc: WorkCenter) => wc.name || wc.code;

/**
 * Await a degradable side-load. Any failure — a real error, or a test double
 * that never stubbed the method — resolves to an empty list, so an optional
 * picker can never block the import flow.
 */
async function loadOrEmpty<T>(load: () => Promise<T[]>): Promise<T[]> {
  try {
    return (await load()) ?? [];
  } catch {
    return [];
  }
}

/**
 * Import failure text.
 *
 * The detail is normalized because 409s on this feature can carry an object
 * rather than a string — and that is ALL this does. The consumed-tie re-import
 * refusal used to be special-cased with a client addendum ("reversing
 * consumption is not available yet"); the RETURN verb has since shipped and the
 * server's refusal is now self-contained (nothing was destroyed, a return does
 * not unlock the rebuild, the remedy is a new work order), so the detail
 * renders verbatim.
 */
function importErrorMessage(err: any): string {
  const detail = toDisplayString(err?.response?.data?.detail).trim();
  return detail || 'Failed to import laser nest package.';
}

function fieldValue(row: EditableRow, field: LaserNestConfidenceField): string {
  switch (field) {
    case 'cnc_number':
      return row.cnc_number;
    case 'material':
      return row.material;
    case 'thickness':
      return row.thickness;
    case 'sheet_size':
      return row.sheet_size;
    case 'planned_runs':
      return row.planned_runs;
  }
}

/** A field needs the amber verify highlight when the extractor marked it low
 *  confidence, or when a PDF-upload row left it blank — until the planner
 *  edits it. */
function fieldNeedsVerify(row: EditableRow, field: LaserNestConfidenceField): boolean {
  if (row.edited[field]) return false;
  if (row.field_confidence?.[field] === 'low') return true;
  const isPdfRow = row.source_pages != null && row.source_pages.length > 0;
  return isPdfRow && fieldValue(row, field).trim() === '';
}

/**
 * Was this row's run count actually read off the sheet?
 *
 * `planned_runs` arrives floored at 1 by the server no matter what happened
 * upstream, so a genuine "1 run" and "neither extraction pass could find a run
 * count" are the SAME number on the wire. The per-field confidence is the only
 * thing that separates them, which is why the wizard counts these out loud
 * instead of letting 42 confident-looking 1s ride into a released work order.
 */
function runsNotRead(row: EditableRow): boolean {
  return !row.edited.planned_runs && row.field_confidence?.planned_runs === 'low';
}

/**
 * Apply (or clear) a nest's sheet-part tie, pulling the part's thickness and
 * sheet size through onto the row.
 *
 * Picking the part is the stronger statement about what will actually be cut:
 * it names a specific stock item with real dimensions, whereas thickness and
 * sheet size are an AI read of a nest report. So the derived values WIN — but
 * visibly, never silently. The row records what was displaced, the cells render
 * in the derived style, and a divergence from a non-empty extractor value gets
 * its own marker, because that divergence is usually the signal that the wrong
 * part was picked.
 *
 * The pull-through is limited to parts `isSheetLikePart` accepts. That is the
 * same predicate behind the picker's default filter, so the one case where the
 * dimension grammar could mis-read — a planner deliberately tying a nest to
 * non-sheet stock through the "show all materials" escape hatch — writes
 * nothing rather than writing angle-iron dimensions onto a sheet.
 *
 * `partId` and `part` are SEPARATE arguments on purpose. A tie can name a part
 * the material list never returned (capped list, deactivated part, failed
 * read), and those ties are the ones a re-import must carry forward — deriving
 * the id from a `Part | undefined` lookup would drop exactly them, which is the
 * silent un-tying this whole path exists to prevent. An absent record costs the
 * spec pull-through and nothing else.
 */
function withSheetPart(
  row: EditableRow,
  partId: number | null,
  part: Part | undefined,
  qtyPerRun?: string
): EditableRow {
  const next: EditableRow = {
    ...row,
    material_part_id: partId,
    qty_per_run: qtyPerRun ?? row.qty_per_run,
    derived: {},
  };

  // Untying (or retying) first restores anything the previous pull-through
  // displaced — but ONLY where the field still holds exactly what was written.
  // If the planner has typed since, their value stands: putting the extractor's
  // read back over it would be a second uncommanded write, which is the whole
  // failure mode this marking exists to prevent.
  const restore = (field: SpecField, current: string): string => {
    const previous = row.derived[field];
    return previous && current === previous.value ? previous.replaced : current;
  };
  next.thickness = restore('thickness', row.thickness);
  next.sheet_size = restore('sheet_size', row.sheet_size);

  if (partId == null || !part || !isSheetLikePart(part)) return next;

  const spec = deriveSheetSpec(part);
  if (spec.thickness) {
    next.derived.thickness = { value: spec.thickness, replaced: next.thickness };
    next.thickness = spec.thickness;
  }
  if (spec.sheetSize) {
    next.derived.sheet_size = { value: spec.sheetSize, replaced: next.sheet_size };
    next.sheet_size = spec.sheetSize;
  }
  return next;
}

/**
 * `withSheetPart` plus the provenance stamp — the single seam every tie change
 * goes through, so a row can never end up with a part id and a stale source.
 *
 * Clearing the part always drops to an untied source, whatever the caller asked
 * for. WHICH untied source matters: `cleared` when a human emptied the picker,
 * `none` when the row simply never had anything. Both are untied and neither
 * serializes a tie — the difference is that `cleared` records an intent the
 * in-flight server pre-fill must not overwrite.
 */
function withTie(
  row: EditableRow,
  partId: number | null,
  part: Part | undefined,
  source: TieSource,
  qtyPerRun?: string
): EditableRow {
  const untiedSource: TieSource = source === 'none' ? 'none' : 'cleared';
  return {
    ...withSheetPart(row, partId, part, qtyPerRun),
    tie_source: partId == null ? untiedSource : source,
  };
}

/** Stable empty shortlist — a fresh `[]` per render would defeat the picker's memo. */
const NO_SHORTLIST: ComboBoxOption[] = [];

/**
 * The server's shortlist for one nest, as picker options pinned to the top.
 *
 * The on-hand hint is omitted rather than shown as 0 when the stock read did not
 * land, matching the picker's own "unknown is not zero" posture.
 */
function shortlistOptions(suggestion: SheetPartSuggestion): ComboBoxOption[] {
  return suggestion.candidates.map((candidate) => ({
    value: String(candidate.part_id),
    label: candidate.part_number ? `${candidate.part_number} — ${candidate.part_name}` : candidate.part_name,
    hint: candidate.on_hand_known
      ? `${formatTieQty(candidate.on_hand)} ${candidate.unit_of_measure || 'EA'} on hand`
      : undefined,
    group: 'Suggested for this nest',
  }));
}

/**
 * Everything the server has to say about one row's sheet, as a tooltip.
 *
 * Composed rather than picking ONE string. `diagnostic` is always set on an
 * ambiguous row, and ambiguous rows are the only ones the AI leg can touch — so
 * returning `diagnostic || reason` made the model's sentence, and every
 * AI_UNAVAILABLE / AI_PICK_OUT_OF_SET advisory, unreachable by construction: the
 * exact inverse of why they are produced.
 */
function suggestionTitle(suggestion: SheetPartSuggestion | null): string | undefined {
  if (!suggestion) return undefined;
  const lines: string[] = [];
  if (suggestion.diagnostic) lines.push(suggestion.diagnostic);
  const top = suggestion.candidates[0];
  if (top?.reason) {
    const attribution = top.basis === 'ai_disambiguated' ? 'Best fit (AI-ranked)' : 'Best fit';
    lines.push(`${attribution}: ${top.part_number || top.part_name} — ${top.reason}`);
  }
  for (const diagnostic of top?.diagnostics ?? []) lines.push(diagnostic.detail);
  return lines.length > 0 ? lines.join('\n\n') : undefined;
}

/** A pre-filled proposal the planner has not confirmed. Not a tie. */
const isSuggested = (row: EditableRow): boolean => row.tie_source === 'suggested' && row.material_part_id != null;

/**
 * The planner has COMMITTED to this row's tie — by accepting the suggestion, by
 * picking a part, or by carrying one forward from an existing allocation.
 *
 * Written as an explicit allowlist rather than `!== 'suggested'`: adding a
 * sixth, uncommitted `TieSource` later must not silently start counting as a
 * real tie everywhere this is used.
 */
const isCommittedSource = (source: TieSource): boolean =>
  source === 'accepted' || source === 'picked' || source === 'prefilled';

/**
 * A REAL tie: a part a human stood behind.
 *
 * Everything that claims stock will move — the "N tied — X sheets deducted"
 * chip, the per-run input, the import payload's tie keys — is gated on this and
 * never on `material_part_id != null`, which is now also true of an unconfirmed
 * suggestion.
 */
const isTied = (row: EditableRow): boolean => row.material_part_id != null && isCommittedSource(row.tie_source);

/** The candidate a row's suggestion is currently pointing at, when there is one. */
function suggestedCandidate(row: EditableRow): SheetPartCandidate | undefined {
  if (row.material_part_id == null) return undefined;
  return row.sheet_suggestion?.candidates.find((candidate) => candidate.part_id === row.material_part_id);
}

/** Sheets this row would consume in total: per-run × runs. */
function rowSheetTotal(row: EditableRow): number {
  return (Number(row.qty_per_run) || 0) * (Number(row.planned_runs) || 0);
}

/** One line of the accept-confirmation rollup: a distinct part and its demand. */
interface SuggestedTieLine {
  partId: number;
  /** Part number where there is one — the string a planner recognizes on a rack. */
  label: string;
  rowCount: number;
  sheetTotal: number;
  /** `null` when the stock read did not land — never a fabricated 0. */
  onHand: number | null;
  unit: string;
}

/**
 * Roll the pending suggestions up BY DISTINCT PART, not by row.
 *
 * This rollup IS the human review, so it is built to make the one wrong line
 * visible rather than to summarize. A 42-nest Miratech package collapses to two
 * lines — `34 x 0.250-60X120-A36` and `4 x 10GA-72X120-CS` — and a sheet that
 * does not belong shows up as a third line with a count of 1, which is loud in a
 * way 42 identically pre-filled dropdowns are not. Ordered by row count
 * descending so the outlier lands at the bottom, where the eye stops.
 */
function rollUpSuggestedTies(
  rows: EditableRow[],
  partsById: Map<number, Part>,
  onHandByPart: Record<number, number> | null
): SuggestedTieLine[] {
  const byPart = new Map<number, SuggestedTieLine>();
  for (const row of rows) {
    if (!isSuggested(row) || row.material_part_id == null) continue;
    const partId = row.material_part_id;
    const existing = byPart.get(partId);
    if (existing) {
      existing.rowCount += 1;
      existing.sheetTotal += rowSheetTotal(row);
      continue;
    }
    const candidate = suggestedCandidate(row);
    const part = partsById.get(partId);
    // The candidate's own stock read wins: it is the server's figure at
    // suggestion time and it says explicitly whether it landed. The wizard's
    // summary map is the fallback, and `null` (unknown) is preserved as null.
    const onHand = candidate?.on_hand_known
      ? candidate.on_hand
      : onHandByPart
        ? (onHandByPart[partId] ?? 0)
        : null;
    byPart.set(partId, {
      partId,
      label: candidate?.part_number || part?.part_number || part?.name || `Part ${partId}`,
      rowCount: 1,
      sheetTotal: rowSheetTotal(row),
      onHand,
      unit: candidate?.unit_of_measure || part?.unit_of_measure || 'EA',
    });
  }
  return Array.from(byPart.values()).sort((a, b) => b.rowCount - a.rowCount || a.label.localeCompare(b.label));
}

/**
 * The confirmation body. One line per distinct part, and the on-hand figure only
 * where the stock will NOT cover the demand — a covered line does not need a
 * number, and a short one is the whole reason to look.
 */
function suggestedTieRollupMessage(lines: SuggestedTieLine[]): string {
  const body = lines.map((line) => {
    const sheets = `${formatTieQty(line.sheetTotal)} ${line.sheetTotal === 1 ? 'sheet' : 'sheets'}`;
    const short = line.onHand != null && line.onHand < line.sheetTotal;
    const stock = short ? ` — ${formatTieQty(line.onHand ?? 0)} ${line.unit} on hand` : '';
    return `${line.rowCount} x ${line.label} — ${sheets}${stock}`;
  });
  // Consumption fires when an OPERATION completes, never per run and never on
  // import — `utils/materialTie.ts` owns this copy everywhere else.
  return [...body, '', 'Material leaves stock as each nest operation completes.'].join('\n');
}

/**
 * The dropped-tie confirmation body.
 *
 * LISTED BY NEST, not rolled up by part — the opposite choice from
 * `suggestedTieRollupMessage` above, and for the opposite reason. That rollup
 * exists to make one wrong line visible among 42 identical ones; this one names
 * the nests the planner has to go back to, and a part-level count ("2 x BRK-100")
 * would say what was lost without saying where to fix it.
 *
 * Capped, because a package can carry dozens and a dialog that scrolls past the
 * buttons is a dialog nobody reads. The remainder is counted rather than
 * truncated silently.
 *
 * Says what the import DOES, in the shop's terms: the tie is cancelled server-
 * side, the nest still runs, and nothing deducts. "The tie is removed" alone
 * reads like tidy-up; "stock is never deducted" is the sentence someone acts on.
 */
const DROPPED_TIE_MESSAGE_LIMIT = 8;

function droppedTieImportMessage(droppedRows: EditableRow[], labels: DroppedTiesBySource): string {
  const listed = droppedRows.slice(0, DROPPED_TIE_MESSAGE_LIMIT);
  const body = listed.map(
    (row) =>
      `${row.cnc_number.trim() || row.source_file} — was tied to ${labels.get(row.source_file) ?? 'a part the shop produces'}`
  );
  const remainder = droppedRows.length - listed.length;
  if (remainder > 0) body.push(`…and ${remainder} more`);
  return [
    `${droppedRows.length === 1 ? 'This nest is' : 'These nests are'} tied to a part the shop produces rather than ` +
      `stock material, so the tie could not be offered back to you:`,
    '',
    ...body,
    '',
    `Importing cancels ${droppedRows.length === 1 ? 'that tie' : 'those ties'} and puts nothing in its place. ` +
      `${droppedRows.length === 1 ? 'The nest' : 'Each nest'} still runs, no shortage is raised, and stock is ` +
      'never deducted when its operation completes.',
    '',
    'Pick the sheet each one really cuts instead if you can.',
  ].join('\n');
}

/**
 * Does the tied part's spec actually disagree with what the extractor read?
 *
 * THICKNESS IS COMPARED NUMERICALLY, and that is the point of this function.
 * A string compare lights the divergence marker on `0.1875` vs `0.188` and on
 * `10 ga` vs `0.1345` — the same sheet written two ways — so a 42-nest package
 * comes back with 42 amber markers and the planner learns to ignore the one that
 * matters. The tolerance mirrors the server matcher's own thickness gate
 * (`THICKNESS_TOLERANCE_IN`), which is 3× tighter than the closest pair of
 * stocked gauges, so it can never call two different sheets the same.
 *
 * Sheet size keeps the string compare: it has no tolerance semantics here, and
 * `72x144` vs `60x120` is not a rounding question.
 */
const THICKNESS_DIVERGENCE_TOLERANCE_IN = 0.002;

function specDiverged(field: SpecField, replaced: string, value: string): boolean {
  const before = replaced.trim();
  if (before === '') return false; // nothing was displaced, so nothing disagrees
  if (field === 'thickness') {
    const readInches = thicknessInches(before);
    const partInches = thicknessInches(value);
    // Only when BOTH sides parse. Either side unreadable falls back to the
    // string compare rather than silently declaring agreement.
    if (readInches != null && partInches != null) {
      return Math.abs(readInches - partInches) > THICKNESS_DIVERGENCE_TOLERANCE_IN;
    }
  }
  return before !== value;
}

/** `[3]` → `p. 3`, `[3,4]` → `p. 3–4`, `[3,4,7]` → `p. 3–4, 7`. */
function formatPageRange(pages: number[]): string {
  const sorted = [...pages].sort((a, b) => a - b);
  const parts: string[] = [];
  let start = sorted[0];
  let prev = sorted[0];
  for (const page of sorted.slice(1)) {
    if (page === prev + 1) {
      prev = page;
      continue;
    }
    parts.push(start === prev ? String(start) : `${start}–${prev}`);
    start = page;
    prev = page;
  }
  parts.push(start === prev ? String(start) : `${start}–${prev}`);
  return `p. ${parts.join(', ')}`;
}

/**
 * Two-step wizard for importing a ZIP of laser-nest sheets — or a bare
 * single/multi-page nest-report PDF — onto an assembly WO.
 *
 *   1. Pick a ZIP or PDF (or, when the server supports it, a folder path).
 *   2. Preview runs AI extraction server-side and returns editable rows; the
 *      planner reviews/corrects them, removing any that shouldn't be imported.
 *      Bare-PDF uploads are segmented server-side into one row per nest, each
 *      carrying its `source_pages` plus per-field confidence.
 *   3. Import re-sends the SAME ZIP/PDF plus the confirmed rows — the backend
 *      matches each row to its PDF by `source_file` (re-splitting a bare PDF by
 *      the echoed `source_pages`) and persists the confirmed values without a
 *      second AI call.
 *
 * The same flow handles a ZIP of CNC *program* files: those preview rows carry
 * `cnc_file_name` instead of an AI-read `cnc_number`/`confidence`, and sending
 * them back unchanged preserves the legacy import behavior.
 *
 * With no `workOrderId` the wizard runs in STANDALONE mode: preview/import hit
 * the /work-orders/laser-nest-packages/standalone endpoints and the import
 * creates a fresh DRAFT laser-cutting WO (no parent, no part) sized to the
 * total planned sheet runs, unless Release immediately is checked.
 */
export default function LaserNestImportWizard({
  open,
  onClose,
  workOrderId,
  workCenterId,
  onImported,
}: LaserNestImportWizardProps) {
  const { showToast } = useToast();
  // Prefix for the per-row dropped-tie notice ids. Instance-scoped rather than a
  // bare row index, so two wizards mounted at once cannot mint the same `id` and
  // point every picker's `aria-describedby` at one of them.
  const noticeIdPrefix = useId();
  const [step, setStep] = useState<WizardStep>('pick');
  const [file, setFile] = useState<File | null>(null);
  const [sourcePath, setSourcePath] = useState('');
  const [fileInputKey, setFileInputKey] = useState(0);

  const [rows, setRows] = useState<EditableRow[]>([]);
  const [packageMeta, setPackageMeta] = useState<PackageMeta | null>(null);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  // Dispatch controls: active work centers (laser-first order) for the
  // standalone package-level pick and the per-row overrides, plus the
  // standalone-only due date ('' = none) and package work-center pick
  // ('' = auto-detect).
  const [workCenters, setWorkCenters] = useState<WorkCenter[]>([]);
  const [dispatchDueDate, setDispatchDueDate] = useState('');
  const [dispatchWorkCenterId, setDispatchWorkCenterId] = useState('');
  const [releaseImmediately, setReleaseImmediately] = useState(false);

  // Sheet-part tie controls: the material list for the pickers, a part_id ->
  // on-hand map for the option hint (null = the stock read didn't land, so no
  // figure is shown), and the package-level default the planner applies to
  // every row at once.
  const [materials, setMaterials] = useState<Part[]>([]);
  const [onHandByPart, setOnHandByPart] = useState<Record<number, number> | null>(null);
  const [packageMaterialPartId, setPackageMaterialPartId] = useState('');
  const [packageQtyPerRun, setPackageQtyPerRun] = useState('1');
  // Sheet parts a pre-filled tie names that the material load didn't return
  // (capped list, deactivated part, failed read). Appended to the options so an
  // existing tie can never render as an empty picker while still riding on the
  // import payload.
  const [extraMaterialOptions, setExtraMaterialOptions] = useState<ComboBoxOption[]>([]);
  const [tiePrefillCount, setTiePrefillCount] = useState(0);
  // Ties the pre-fill refused to carry across, per nest. See `DroppedTiesBySource`.
  const [droppedTies, setDroppedTies] = useState<DroppedTiesBySource>(NO_DROPPED_TIES);
  /**
   * The rows of an Import parked behind the drop confirmation, or null when no
   * such import is pending. Held as ROWS rather than a boolean because the
   * accept-and-import path confirms suggestions first and submits the ACCEPTED
   * rows, which `rows` does not yet hold at that moment.
   */
  const [pendingTieDropImport, setPendingTieDropImport] = useState<EditableRow[] | null>(null);
  /**
   * Which act opened the accept-confirmation, or null when it is closed. Both
   * entry points land on the SAME dialog; the only difference is whether
   * confirming also proceeds with the import.
   */
  const [confirmIntent, setConfirmIntent] = useState<'accept' | 'accept-and-import' | null>(null);

  // --- Parts table (PR 6) ---------------------------------------------------
  // The unit the find numbers are read against ('' = the server matches each nest by its Job),
  // the unit count for the quantity cross-check ('' skips it — owner decision Q2), the
  // package-wide quantity warnings, and which nests have their parts sub-table open.
  const [partsUnitId, setPartsUnitId] = useState('');
  const [parentWorkOrderId, setParentWorkOrderId] = useState('');
  const [partsUnitsText, setPartsUnitsText] = useState('');
  const [partsQuantityWarnings, setPartsQuantityWarnings] = useState<string[]>([]);
  const [expandedParts, setExpandedParts] = useState<ReadonlySet<string>>(() => new Set());
  // PR 6d: the explicit "Read with AI" per text-less nest PDF, keyed by `source_file`.
  const [aiReading, setAiReading] = useState<ReadonlySet<string>>(() => new Set());
  const [aiReadErrors, setAiReadErrors] = useState<Readonly<Record<string, string>>>({});
  const [partsMatching, setPartsMatching] = useState(false);
  const [partsMatchError, setPartsMatchError] = useState<string | null>(null);
  const [partsAcceptAllOpen, setPartsAcceptAllOpen] = useState(false);
  // Assembly parts offered by the unit picker, and the BOM lines of each unit in use, as picker
  // candidates. Both are degradable side-loads: without them the picker offers the matcher's own.
  const [assemblyUnits, setAssemblyUnits] = useState<NestPartUnit[]>([]);
  const [unitLinesById, setUnitLinesById] = useState<ReadonlyMap<number, NestPartCandidate[]>>(() => new Map());
  const partsMatchGenerationRef = useRef(0);
  /** `unit|units` the current rows were matched with; a change re-runs the matcher. */
  const partsMatchedKeyRef = useRef('|');
  const debouncedPartsUnits = useDebouncedValue(partsUnitsText, 400);

  // Reset everything whenever the wizard (re)opens, then load the active work
  // centers for the dispatch picks. In standalone mode the package pick
  // defaults to the caller's workCenterId, else the preferred laser (Ermaksan
  // fiber first — never a tube laser); "(auto-detect)" stays available.
  useEffect(() => {
    if (!open) return;
    setStep('pick');
    setFile(null);
    setSourcePath('');
    setRows([]);
    setPackageMeta(null);
    setLoading(false);
    setError('');
    setFileInputKey((k) => k + 1);
    setDispatchDueDate('');
    setDispatchWorkCenterId(workCenterId != null ? String(workCenterId) : '');
    setReleaseImmediately(false);
    setPackageMaterialPartId('');
    setPackageQtyPerRun('1');
    setExtraMaterialOptions([]);
    setTiePrefillCount(0);
    setDroppedTies(NO_DROPPED_TIES);
    setPendingTieDropImport(null);
    setConfirmIntent(null);
    setPartsUnitId('');
    setPartsUnitsText('');
    setPartsQuantityWarnings([]);
    setExpandedParts(new Set());
    setPartsMatching(false);
    setPartsMatchError(null);
    setPartsAcceptAllOpen(false);
    partsMatchGenerationRef.current += 1;
    partsMatchedKeyRef.current = '|';
    // Supersede any tie pre-fill still in flight from the previous session, so
    // it cannot write the last package's ties onto a freshly opened wizard.
    previewGenerationRef.current += 1;

    let cancelled = false;
    (async () => {
      // Every load here is optional chrome for the review step, so each one
      // degrades on its own: a dead /materials must not cost the WC picks, and
      // the stock summary is read exactly ONCE per wizard open (it is
      // unpaginated and returns every stock row in the tenant — never per row,
      // never per keystroke).
      const [centers, materialParts, stock] = await Promise.all([
        loadOrEmpty<WorkCenter>(() => api.getWorkCenters(true)),
        loadOrEmpty<Part>(() => api.getMaterials({ active_only: true, limit: MATERIAL_OPTION_LIMIT })),
        loadOrEmpty<InventorySummaryRow>(() => api.getInventorySummary()),
      ]);
      if (cancelled) return;

      const sorted = sortWorkCentersForLaserDispatch(centers.filter((wc) => wc.is_active));
      setWorkCenters(sorted);
      setMaterials(materialParts);
      // An empty read is treated as "unknown" rather than "everything is zero":
      // a failed load and a tenant with no stock are indistinguishable here, and
      // a fabricated 0 on hand is the worse of the two errors.
      if (stock.length === 0) {
        setOnHandByPart(null);
      } else {
        const onHand: Record<number, number> = {};
        for (const item of stock) {
          if (item && typeof item.part_id === 'number') onHand[item.part_id] = Number(item.total_on_hand) || 0;
        }
        setOnHandByPart(onHand);
      }
      if (workOrderId == null && workCenterId == null) {
        const preferred = defaultLaserWorkCenter(sorted);
        if (preferred) setDispatchWorkCenterId(String(preferred.id));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, workOrderId, workCenterId]);

  /** Loaded material parts by id, for the spec pull-through and option labels. */
  const partsById = useMemo(() => {
    const index = new Map<number, Part>();
    for (const part of materials) index.set(part.id, part);
    return index;
  }, [materials]);

  // Mirror of `partsById` readable from the un-awaited tie pre-fill, which
  // outlives the render that created it (see `prefillTiesFromExistingNests`).
  const partsByIdRef = useRef(partsById);
  partsByIdRef.current = partsById;

  // Bumped on every preview. The tie pre-fill compares against it after each
  // await so a result from a superseded preview can never write over the
  // current one's state.
  const previewGenerationRef = useRef(0);

  /**
   * Everything the pickers must offer beyond the loaded material list: the ties
   * a re-import pre-filled, plus every part the server's suggestions name.
   *
   * Both exist for the same reason. `/materials` is read with a hard cap and the
   * server matches against a much larger catalog, so a suggested part — and in
   * particular an AUTO-FILLED one — can easily be absent from the local list. A
   * row whose picker renders blank while `material_part_id` is set is the exact
   * shape that silently unties a work order, so anything the wizard can select
   * has to be selectable.
   *
   * Ambiguous rows contribute their whole shortlist: that is the feature — the
   * planner picks from 2, not from 500. Pre-filled ties win any collision, being
   * decisions someone already committed. `SheetPartPicker` dedupes again on its
   * own side, so a candidate already in the catalog list is never doubled.
   */
  const pickerExtraOptions = useMemo(() => {
    const byValue = new Map<string, ComboBoxOption>();
    for (const option of extraMaterialOptions) byValue.set(option.value, option);
    const offer = (candidate: SheetPartCandidate) => {
      const value = String(candidate.part_id);
      if (byValue.has(value)) return;
      byValue.set(value, {
        value,
        label: [candidate.part_number, candidate.part_name].filter(Boolean).join(' — ') || `Part ${candidate.part_id}`,
        // Same phrasing as the catalog options ("on hand", never "available"),
        // and omitted entirely when the stock read did not land.
        hint: candidate.on_hand_known
          ? `${formatTieQty(candidate.on_hand)} ${candidate.unit_of_measure || 'EA'} on hand`
          : undefined,
      });
    };
    for (const row of rows) {
      const suggestion = row.sheet_suggestion;
      if (!suggestion) continue;
      if (suggestion.status === 'ambiguous') {
        suggestion.candidates.forEach(offer);
        continue;
      }
      const autoFilled = suggestion.candidates.find((c) => c.part_id === suggestion.auto_fill_part_id);
      if (autoFilled) offer(autoFilled);
    }
    return Array.from(byValue.values());
  }, [extraMaterialOptions, rows]);

  const hasPicker = materials.length > 0 || pickerExtraOptions.length > 0;

  /**
   * Pre-fill each row's sheet-part picker from the tie the matching nest
   * already carries.
   *
   * A re-import CANCELS and DETACHES every existing tie as it rebuilds the
   * operations, so a package that comes back with empty pickers silently
   * un-ties the work order with no signal. Matching is by the nest's stored
   * `cnc_file_path`, which is exactly the preview row's `source_file` (the
   * backend rejects duplicates, so it is unique within a package).
   *
   * Entirely degradable and read-only: no ties, an older server, or a
   * parent-addressed import (whose ties live on the laser CHILD work order,
   * not on the parent) simply leaves the pickers empty.
   *
   * IT RUNS UN-AWAITED, BEHIND AN ALREADY-INTERACTIVE SCREEN. The review step
   * renders the moment the preview resolves, while this is still fetching, so
   * two things have to be true and neither is automatic:
   *
   *  - It must never overwrite a pick the planner made in that window. A stale
   *    server tie replacing a deliberate choice is the same end state the whole
   *    feature guards against — importing a part nobody chose, depleting the
   *    wrong heat lot — and unlike the spec pull-through it leaves no marking
   *    and nothing to restore. Hence the skip below: the pre-fill only ever
   *    fills a row the planner has not spoken about — never one they committed
   *    to, and never one they deliberately CLEARED (`cleared`, not `none`),
   *    which with suggestions in play is the expected first interaction on a
   *    pre-filled row the planner knows is wrong.
   *  - It must not land on a DIFFERENT preview. Back → re-Preview while this is
   *    in flight would otherwise write the old package's part options and its
   *    "N existing ties pre-filled" chip over the new package's reset state.
   *    `generation` is the guard, checked after every await.
   */
  const prefillTiesFromExistingNests = async (previewRows: EditableRow[], generation: number) => {
    if (workOrderId == null || previewRows.length === 0) return;

    let ties: MaterialAllocation[] = [];
    let workOrder: { operations?: Array<{ id?: number; laser_nest?: { cnc_file_path?: string | null } | null }> } = {};
    try {
      [ties, workOrder] = await Promise.all([
        api.getMaterialAllocations(workOrderId, false),
        api.getWorkOrder(workOrderId),
      ]);
    } catch {
      return; // the pre-fill is a safety net, never a gate on the review step
    }
    if (previewGenerationRef.current !== generation) return;

    const sourceByOperation = new Map<number, string>();
    for (const operation of workOrder?.operations ?? []) {
      const path = operation?.laser_nest?.cnc_file_path;
      if (operation?.id != null && path) sourceByOperation.set(operation.id, path);
    }

    const tieBySource = new Map<string, MaterialAllocation>();
    // Ties pointing at a part the shop PRODUCES. Recorded PER NEST, never
    // pre-filled, and never added to `extraMaterialOptions` — surfacing one as a
    // picker option would make the bad tie re-selectable, which is the opposite
    // of closing it.
    const dropped = new Map<string, string>();
    for (const tie of ties ?? []) {
      // OPEN operation-scoped ties only. `closed` is never written (a fully
      // consumed tie stays `open`), so `open` IS the live set, and a
      // work-order-scoped tie is not a nest tie.
      if (tie.status !== 'open' || tie.work_order_operation_id == null) continue;
      const source = sourceByOperation.get(tie.work_order_operation_id);
      if (!source) continue;
      // A MANUFACTURED / ASSEMBLY part is the OUTPUT of a job, never an input:
      // pre-filling one would carry a bad tie straight into the import payload.
      //
      // A NULL OR ABSENT `part_type` IS NOT A PRODUCTION PART. An older server
      // sends no `part_type` at all, and `isProductionPartType(null)` is false,
      // so every tie from one pre-fills exactly as it does today. That fallback
      // is the difference between degrading gracefully and silently untying
      // every nest on a work order the moment the client is ahead of the API.
      if (isProductionPartType(tie.part_type)) {
        dropped.set(source, droppedTieLabel(tie));
        continue;
      }
      tieBySource.set(source, tie);
    }
    // SET BEFORE THE EARLY RETURN BELOW, and this ordering is the whole point.
    // A package whose ONLY ties are produced-part ties leaves `tieBySource`
    // empty, so returning first left row state untouched and those nests
    // rendered indistinguishably from ones that were never tied — the single
    // case where the drop is total is the one case nothing on screen said so.
    setDroppedTies(dropped.size > 0 ? dropped : NO_DROPPED_TIES);
    if (dropped.size > 0) {
      // WARNING, not error: the pre-fill did run and the review step is usable —
      // it just could not carry these ties across, and the planner has to
      // re-pick before importing. `success` would hide that; `error` would
      // claim a failure that did not happen.
      //
      // The toast is the INTERRUPTION, not the record. It expires long before
      // the Import click, so the durable surfaces — the per-row notice, the
      // summary chip, and the confirm — are what `droppedTies` above feeds.
      showToast(
        'warning',
        `${dropped.size} nest${dropped.size === 1 ? ' was' : 's were'} tied to a part that is not ` +
          'stock material — re-pick the sheet before importing.'
      );
    }
    if (tieBySource.size === 0) return;

    setRows((prev) =>
      prev.map((row) => {
        const tie = tieBySource.get(row.source_file);
        // PRECEDENCE, stated once: server tie > planner pick > suggestion.
        //
        // A persisted allocation outranks an unconfirmed suggestion — a human
        // already committed that decision, and the machine's proposal is only a
        // proposal. It does NOT outrank anything the planner has committed to
        // while this was in flight, whether they picked it or accepted the
        // suggestion: that is a deliberate choice made seconds ago, and
        // overwriting it is the same end state the whole feature guards against
        // (importing a part nobody chose), with nothing marked and nothing to
        // restore.
        if (!tie || row.tie_source === 'cleared' || isCommittedSource(row.tie_source)) return row;
        // Routed through the same helper as a manual pick, so a pre-filled tie
        // pulls its sheet spec through exactly like one the planner chooses.
        // The part record is read from a ref rather than the render-time memo:
        // this function was created by the render that handled the Preview
        // click, and /materials may only have landed after it — a stale empty
        // map would cost a pre-filled tie the spec pull-through that the very
        // same part gets when picked by hand.
        return withTie(
          row,
          tie.part_id,
          partsByIdRef.current.get(tie.part_id),
          'prefilled',
          String(tie.qty_per_run ?? 1)
        );
      })
    );
    // Keep every tied part selectable even if it is missing from the material
    // list (capped, deactivated, or a failed load). DEDUPED BY PART: a package
    // cut entirely from one sheet is the ordinary shape, not an exotic one, and
    // `tieBySource` is keyed per NEST — mapping it straight through pushed the
    // same option once per tied nest, which renders duplicate rows in the
    // picker and trips React's duplicate-key warning.
    const optionByPartId = new Map<number, ComboBoxOption>();
    for (const tie of Array.from(tieBySource.values())) {
      if (optionByPartId.has(tie.part_id)) continue;
      optionByPartId.set(tie.part_id, {
        value: String(tie.part_id),
        label: [tie.part_number, tie.part_name].filter(Boolean).join(' — ') || `Part ${tie.part_id}`,
      });
    }
    setExtraMaterialOptions(Array.from(optionByPartId.values()));
    setTiePrefillCount(tieBySource.size);
  };

  const hasInput = Boolean(file) || sourcePath.trim().length > 0;

  const handlePreview = async () => {
    if (!hasInput) {
      setError('Choose a ZIP package or a nest-report PDF (single or multi-page), or enter a folder path.');
      return;
    }
    setLoading(true);
    setError('');
    // Claim this preview before the request goes out, so an in-flight pre-fill
    // from a previous one is already superseded by the time it resolves.
    const generation = ++previewGenerationRef.current;
    try {
      const input = { file, source_path: sourcePath.trim() || undefined };
      const result =
        workOrderId != null
          ? await api.previewLaserNestPackage(workOrderId, input)
          : await api.previewLaserNestPackageStandalone(input);
      const editable = result.nests.map(toEditable);
      setRows(editable);
      setPackageMeta({
        source_page_count: result.source_page_count ?? null,
        skipped_pages: result.skipped_pages ?? [],
        segmentation_warning: result.segmentation_warning ?? null,
      });
      setExtraMaterialOptions([]);
      setTiePrefillCount(0);
      setDroppedTies(NO_DROPPED_TIES);
      setPendingTieDropImport(null);
      // A fresh preview is matched by each nest's Job with no unit count: start the parts review
      // from exactly what the server proposed.
      partsMatchGenerationRef.current += 1;
      partsMatchedKeyRef.current = '|';
      setPartsUnitId('');
      setPartsUnitsText('');
      setPartsQuantityWarnings(result.parts_quantity_warnings ?? []);
      setExpandedParts(new Set());
      setAiReading(new Set());
      setAiReadErrors({});
      setPartsMatching(false);
      setPartsMatchError(null);
      setStep('review');
      void prefillTiesFromExistingNests(editable, generation);
    } catch (err: any) {
      setError(err?.response?.data?.detail || 'Failed to preview laser nest package.');
    } finally {
      setLoading(false);
    }
  };

  /** Edit one extracted field: applies the value and marks the field as
   *  planner-touched so its low-confidence highlight clears. A hand-typed spec
   *  also drops its "from sheet part" marking — the value is the planner's now,
   *  and the tie must not silently reclaim it. */
  const updateField = (index: number, field: LaserNestConfidenceField, value: string) => {
    setRows((prev) =>
      prev.map((row, i) => {
        if (i !== index) return row;
        const next = { ...row, [field]: value, edited: { ...row.edited, [field]: true } };
        if (field === 'thickness' || field === 'sheet_size') {
          const derived = { ...row.derived };
          delete derived[field];
          next.derived = derived;
        }
        return next;
      })
    );
  };

  const removeRow = (index: number) => {
    setRows((prev) => prev.filter((_, i) => i !== index));
  };

  /** Per-row WC override; '' clears back to the package default. */
  const updateRowWorkCenter = (index: number, value: string) => {
    setRows((prev) =>
      prev.map((row, i) => (i === index ? { ...row, work_center_id: value ? Number(value) : null } : row))
    );
  };

  // The two tie fields deliberately do NOT go through `updateField`: that helper
  // is typed to the AI-extracted `LaserNestConfidenceField`s and stamps the
  // confidence `edited` map. There is no AI-read part id — a tie is always an
  // explicit human pick — so neither field gets confidence treatment.

  /** Per-row sheet-part tie; '' leaves the nest untied. */
  const updateRowMaterialPart = (index: number, value: string) => {
    const partId = value ? Number(value) : null;
    setRows((prev) =>
      prev.map((row, i) =>
        i === index
          ? withTie(row, partId, partId != null ? partsById.get(partId) : undefined, 'picked')
          : row
      )
    );
  };

  /** Sheets consumed per completed run on a tied row. */
  const updateRowQtyPerRun = (index: number, value: string) => {
    setRows((prev) => prev.map((row, i) => (i === index ? { ...row, qty_per_run: value } : row)));
  };

  /**
   * Package-level default: stamp the picked sheet part + qty onto EVERY row,
   * pulling its thickness / sheet size through with it.
   *
   * Deliberately an explicit action rather than a fuzzy auto-match off the
   * AI-extracted `material` text — a wrong tie depletes the wrong heat lot into
   * an as-built record. Rows stay individually editable afterwards.
   */
  const applyPackageMaterial = () => {
    if (!packageMaterialPartId) return;
    const partId = Number(packageMaterialPartId);
    const part = partsById.get(partId);
    const qty = packageQtyPerRun.trim() || '1';
    setRows((prev) => prev.map((row) => withTie(row, partId, part, 'picked', qty)));
  };

  /**
   * Confirm every pending suggestion at once.
   *
   * Mechanically identical to a bulk explicit pick — the same `withSheetPart`
   * every manual pick runs through, so the accepted part pulls its thickness and
   * sheet size onto the row exactly as if the planner had searched for it.
   *
   * The source becomes `accepted`, NOT `picked`. Both are committed and behave
   * identically everywhere in the UI; they are separated for one reason, in the
   * audit row: "the planner took the machine's suggestion" and "the planner
   * chose this themselves" are different facts, and the breadcrumb exists
   * precisely to tell them apart later.
   *
   * Returns the updated rows rather than only setting state: the accept-and-
   * import path submits in the same click, and `rows` would still hold the
   * pre-accept value when it did.
   */
  const acceptSuggestedTies = (current: EditableRow[]): EditableRow[] => {
    const next = current.map((row) =>
      isSuggested(row) && row.material_part_id != null
        ? withTie(row, row.material_part_id, partsById.get(row.material_part_id), 'accepted')
        : row
    );
    setRows(next);
    return next;
  };

  /**
   * The first thing wrong with the batch, or null. Surfaced before the backend
   * rejects the whole package — and before the accept dialog opens, so a blank
   * CNC number is fixed while the planner is still looking at the grid rather
   * than after they have confirmed a page of ties.
   */
  const validateRows = (candidateRows: EditableRow[]): string | null => {
    if (candidateRows.length === 0) return 'Add at least one nest to import.';
    if (workOrderId == null && !partsUnitId && previewUnits(candidateRows).length === 0) {
      return 'Pick the assembly this nest package is cutting for.';
    }
    // Each row needs a CNC number (the operator-facing program number) and a
    // whole-sheet run count from 1 to MAX_PLANNED_RUNS (the import route's own
    // bound, whose 400 would otherwise arrive as a raw validation dump).
    for (const row of candidateRows) {
      if (!row.cnc_number.trim()) return `Enter a CNC number for ${row.source_file}.`;
      const runs = Number(row.planned_runs);
      if (!Number.isInteger(runs) || runs < 1) {
        return `Runs for ${row.source_file} must be a whole number of at least 1.`;
      }
      if (runs > MAX_PLANNED_RUNS) {
        return `Runs for ${row.source_file} must be at most 9,999 per nest.`;
      }
      // A tied row needs a real per-run quantity (the API enforces > 0). A qty
      // is never sent without a part, and a 0 is never sent at all. Checked for
      // a pending suggestion too: it is about to become a tie one click from
      // now, and refusing it then would be a dead end.
      if (row.material_part_id != null) {
        const perRun = Number(row.qty_per_run);
        if (!Number.isFinite(perRun) || perRun <= 0) {
          return `Sheets per run for ${row.source_file} must be greater than 0.`;
        }
      }
    }
    return null;
  };

  const submitImport = async (rowsToImport: EditableRow[]) => {
    const problem = validateRows(rowsToImport);
    if (problem) {
      setError(problem);
      return;
    }

    const confirmed: LaserNestImportRow[] = rowsToImport.map((row) => ({
      source_file: row.source_file,
      cnc_number: row.cnc_number.trim(),
      nest_name: row.nest_name.trim() || row.cnc_number.trim(),
      planned_runs: Number(row.planned_runs),
      material: row.material.trim() || null,
      thickness: row.thickness.trim() || null,
      sheet_size: row.sheet_size.trim() || null,
      // PDF uploads: echo the preview's page split back verbatim — the backend
      // re-splits the re-sent PDF by these pages and 400s on a mismatch.
      ...(row.source_pages != null ? { source_pages: row.source_pages } : {}),
      // Per-nest WC override rides along only when the planner set one.
      ...(row.work_center_id != null ? { work_center_id: row.work_center_id } : {}),
      // Same spread-only-when-set rule for the sheet-part tie: an untied row's
      // payload stays byte-identical to a pre-feature import.
      //
      // AN UNCONFIRMED SUGGESTION IS NOT A TIE and can never reach the wire.
      // The dialog is what normally stops it, and this is the structural guard
      // behind the dialog: the tie keys are spread only for a part a human stood
      // behind, so no future flow change can turn a machine's proposal into
      // inventory depletion by accident.
      ...(isTied(row)
        ? { material_part_id: row.material_part_id, qty_per_run: Number(row.qty_per_run) }
        : {}),
      // The parts table rides along only for a nest whose PDF has one, so a CNC-file or text-less
      // row stays byte-identical to a pre-PR-6 import. The server re-reads the rows from the PDF;
      // only the planner's decisions are sent (a suggestion is sent as nothing and stays proposed).
      ...(hasPartsTable(row)
        ? {
            // An AI-read table (PR 6d) has nothing the server can re-read from the PDF: its rows come
            // from the signed AI read, and they import as proposals only (no decision may confirm one).
            ...(isAiReadTable(row.parts_table) && row.ai_read_token
              ? { parts: [], ai_read_token: row.ai_read_token }
              : { parts: partDecisions(row.parts) }),
            ...(parseUnits(partsUnitsText) != null ? { units: parseUnits(partsUnitsText) } : {}),
          }
        : {}),
      // Assembly tag rides on every row, including CNC / no-table nests, so a standalone
      // import can store laser_nests.unit_part_id even when there is no parts table.
      ...(partsUnitId ? { unit_part_id: Number(partsUnitId) } : {}),
    }));

    // How each COMMITTED tie came to be, in the server's closed vocabulary
    // (`_SHEET_MATCH_PROVENANCE_VALUES` in work_orders.py, docs/API.md
    // "Provenance on import"). Recorded on the WO-level audit row so "did the
    // suggestions actually get used, and did planners keep them?" stays
    // answerable later.
    //
    // Rows with no committed tie are OMITTED rather than sent as a fifth value.
    // An untied row and an unconfirmed suggestion both serialize no tie, so a
    // provenance entry for either would describe a decision nobody made — and
    // this is an append-only audit row, the one someone reads when asking why
    // the wrong lot was depleted. Absent is honest; invented is not.
    const provenance: SheetMatchProvenance = {};
    for (const row of rowsToImport) {
      const recorded = PROVENANCE_BY_TIE_SOURCE[row.tie_source];
      if (recorded) provenance[row.source_file] = recorded;
    }

    setLoading(true);
    setError('');
    try {
      const input = {
        file,
        source_path: sourcePath.trim() || undefined,
        rows: confirmed,
        sheet_match_provenance: provenance,
      };
      const result =
        workOrderId != null
          ? await api.importLaserNestPackage(workOrderId, {
              ...input,
              work_center_id: workCenterId ?? undefined,
              release: releaseImmediately,
            })
          : await api.importLaserNestPackageStandalone({
              ...input,
              // Standalone dispatch strip: only send concrete picks.
              due_date: dispatchDueDate || undefined,
              work_center_id: dispatchWorkCenterId ? Number(dispatchWorkCenterId) : undefined,
              release: releaseImmediately,
              parent_work_order_id: parentWorkOrderId ? Number(parentWorkOrderId) : undefined,
            });
      onImported(result?.child_work_order?.id);
    } catch (err: any) {
      setError(importErrorMessage(err));
      setLoading(false); // keep the wizard open so the planner can retry
    }
  };

  // --- Parts table (PR 6) ---------------------------------------------------

  const partsRowsPresent = rows.some(hasPartsTable);

  // The unit picker's assembly options: loaded once the review shows a parts table. Degradable.
  useEffect(() => {
    if (step !== 'review' || assemblyUnits.length > 0) return;
    if (!partsRowsPresent && workOrderId != null) return;
    let cancelled = false;
    void loadOrEmpty<Part>(() => api.getParts({ part_type: 'assembly', active_only: true, limit: 500 })).then(
      (parts) => {
        if (cancelled) return;
        setAssemblyUnits(
          parts.map((part) => ({
            part_id: part.id,
            part_number: part.part_number,
            part_name: part.name,
            drawing_number: (part as Part & { drawing_number?: string | null }).drawing_number ?? null,
          }))
        );
      }
    );
    return () => {
      cancelled = true;
    };
  }, [step, partsRowsPresent, assemblyUnits.length]);

  // Each unit in use: its BOM lines become every row's manual-pick options. Degradable.
  const unitIdsKey = rows
    .map((row) => row.parts_table?.unit?.part_id)
    .filter((id): id is number => id != null)
    .sort((a, b) => a - b)
    .join(',');
  useEffect(() => {
    const ids = Array.from(new Set(unitIdsKey ? unitIdsKey.split(',').map(Number) : []));
    const missing = ids.filter((id) => !unitLinesById.has(id));
    if (missing.length === 0) return;
    let cancelled = false;
    void Promise.all(
      missing.map(async (unitId) => {
        try {
          const bom = (await api.getBOMByPart(unitId)) as BOM | null;
          const lines = (bom?.items ?? [])
            .map(bomLineCandidate)
            .filter((line): line is NestPartCandidate => line !== null);
          return [unitId, lines] as const;
        } catch {
          return [unitId, [] as NestPartCandidate[]] as const;
        }
      })
    ).then((loaded) => {
      if (cancelled) return;
      setUnitLinesById((prev) => {
        const next = new Map(prev);
        for (const [unitId, lines] of loaded) next.set(unitId, lines);
        return next;
      });
    });
    return () => {
      cancelled = true;
    };
  }, [unitIdsKey, unitLinesById]);

  // A picked unit or a typed unit count re-runs the matcher (a pure read on the server). Only an
  // exact, unique find # is ever proposed; a planner's own decisions survive a units-only change.
  useEffect(() => {
    if (step !== 'review') return;
    const units = parseUnits(debouncedPartsUnits);
    const key = `${partsUnitId}|${units ?? ''}`;
    if (key === partsMatchedKeyRef.current) return;
    const targets = rows.filter(hasPartsTable);
    if (targets.length === 0) {
      partsMatchedKeyRef.current = key;
      return;
    }
    const unitChanged = partsMatchedKeyRef.current.split('|')[0] !== partsUnitId;
    const generation = ++partsMatchGenerationRef.current;
    // Claimed before the request so a re-render while it is in flight does not send it twice.
    partsMatchedKeyRef.current = key;
    setPartsMatching(true);
    setPartsMatchError(null);
    api
      .matchLaserNestParts({
        unit_part_id: partsUnitId ? Number(partsUnitId) : null,
        units,
        nests: targets.map((row) => ({
          key: row.source_file,
          job: row.parts_table?.job ?? null,
          runs: row.parts_table?.runs ?? null,
          rows: (row.parts_table?.rows ?? []).map((part) => ({
            row_index: part.row_index,
            reference_raw: part.reference_raw,
            sheet_qty: part.sheet_qty,
            total_qty: part.total_qty,
            missing_qty: part.missing_qty,
          })),
        })),
      })
      .then((result) => {
        if (generation !== partsMatchGenerationRef.current) return;
        const byKey = new Map(result.nests.map((nest) => [nest.key, nest]));
        setRows((prev) =>
          prev.map((row) => {
            const matched = row.parts_table ? byKey.get(row.source_file) : undefined;
            if (!matched || !row.parts_table) return row;
            const table: NestPartsTablePreview = {
              ...row.parts_table,
              rows: matched.rows,
              unit: matched.unit ?? null,
              unit_candidates: matched.unit_candidates,
              warnings: matched.warnings,
            };
            return { ...row, parts_table: table, parts: mergeRematchedParts(row.parts, table, !unitChanged) };
          })
        );
        setPartsQuantityWarnings(result.quantity_warnings);
      })
      .catch((err: unknown) => {
        if (generation !== partsMatchGenerationRef.current) return;
        // The key stays claimed so one refusal is not retried on every render; changing the
        // unit or the count tries again.
        setPartsMatchError(
          toDisplayString((err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail) ||
            'Could not match the parts.'
        );
      })
      .finally(() => {
        if (generation === partsMatchGenerationRef.current) setPartsMatching(false);
      });
  }, [step, partsUnitId, debouncedPartsUnits, rows]);

  const updateRowParts = (sourceFile: string, change: (parts: EditableNestPart[]) => EditableNestPart[]) => {
    setRows((prev) =>
      prev.map((row) => (row.source_file === sourceFile ? { ...row, parts: change(row.parts) } : row))
    );
  };

  /** A planner's pick (null clears the row on purpose: stored unmatched, never re-proposed). */
  const pickNestPart = (sourceFile: string, rowIndex: number, partId: number | null) => {
    updateRowParts(sourceFile, (parts) =>
      parts.map((part) =>
        part.row.row_index === rowIndex
          ? { ...part, part_id: partId, source: partId == null ? 'cleared' : 'picked' }
          : part
      )
    );
  };

  const acceptNestPart = (sourceFile: string, rowIndex: number) => {
    updateRowParts(sourceFile, (parts) =>
      parts.map((part) =>
        part.row.row_index === rowIndex && part.source === 'suggested' ? { ...part, source: 'accepted' } : part
      )
    );
  };

  const toggleNestParts = (sourceFile: string) => {
    setExpandedParts((prev) => {
      const next = new Set(prev);
      if (next.has(sourceFile)) next.delete(sourceFile);
      else next.add(sourceFile);
      return next;
    });
  };

  /**
   * PR 6d: the planner's explicit "Read with AI" on one text-less nest PDF. Non-optimistic: the
   * table appears only from the server's answer, and a refusal (AI reading off for the company, an
   * API token, ...) is shown verbatim under the button. The AI rows are matched by the server like
   * a text read's — proposals only — and nothing is written until the import.
   */
  const readNestPartsWithAi = async (sourceFile: string) => {
    const row = rows.find((candidate) => candidate.source_file === sourceFile);
    // The AI read is bound to the uploaded package: a server folder path cannot be AI-read.
    if (!row || !file || !canOfferAiRead(row.parts_table) || aiReading.has(sourceFile)) return;
    const generation = previewGenerationRef.current;
    setAiReading((prev) => new Set(prev).add(sourceFile));
    setAiReadErrors((prev) => {
      const next = { ...prev };
      delete next[sourceFile];
      return next;
    });
    try {
      const result = await api.aiReadLaserNestParts({
        file,
        source_file: sourceFile,
        source_pages: row.source_pages,
        unit_part_id: partsUnitId ? Number(partsUnitId) : null,
        units: parseUnits(partsUnitsText),
        cnc_number: row.cnc_number.trim() || null,
      });
      // A new preview while this was in flight replaced every row: drop the stale answer.
      if (generation !== previewGenerationRef.current) return;
      const table = markAiRead(result.parts_table);
      setRows((prev) =>
        prev.map((candidate) =>
          candidate.source_file === sourceFile
            ? {
                ...candidate,
                parts_table: table,
                parts: toEditableParts(table),
                ai_read_token: result.ai_read_token ?? null,
              }
            : candidate
        )
      );
      if (table.rows.length > 0) setExpandedParts((prev) => new Set(prev).add(sourceFile));
      if (result.quantity_warnings?.length) {
        setPartsQuantityWarnings((prev) => Array.from(new Set([...prev, ...(result.quantity_warnings ?? [])])));
      }
    } catch (err: unknown) {
      if (generation !== previewGenerationRef.current) return;
      setAiReadErrors((prev) => ({
        ...prev,
        [sourceFile]:
          toDisplayString((err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail) ||
          'Could not read the parts table with AI.',
      }));
    } finally {
      if (generation === previewGenerationRef.current) {
        setAiReading((prev) => {
          const next = new Set(prev);
          next.delete(sourceFile);
          return next;
        });
      }
    }
  };

  // AI-read rows (PR 6d) import as proposals only, so accept-all never touches them.
  const handleConfirmAcceptAllParts = () => {
    setRows((prev) =>
      prev.map((row) => (isAiReadTable(row.parts_table) ? row : { ...row, parts: acceptSuggestedParts(row.parts) }))
    );
    setPartsAcceptAllOpen(false);
  };

  const partsCounts = useMemo(() => countNestParts(rows.flatMap((row) => row.parts)), [rows]);
  const acceptableSuggested = useMemo(
    () =>
      countNestParts(rows.filter((row) => !isAiReadTable(row.parts_table)).flatMap((row) => row.parts)).suggested,
    [rows]
  );

  /** The accept-all confirm, rolled up by distinct part. */
  const partsAcceptAllMessage = useMemo(() => {
    const byPart = new Map<number, { label: string; rows: number }>();
    for (const row of rows) {
      if (isAiReadTable(row.parts_table)) continue;
      for (const part of row.parts) {
        if (part.source !== 'suggested' || part.part_id == null) continue;
        const label =
          [part.row.find_number ? `#${part.row.find_number}` : null, part.row.part_number, part.row.part_name]
            .filter(Boolean)
            .join(' — ') || `Part ${part.part_id}`;
        const entry = byPart.get(part.part_id) ?? { label, rows: 0 };
        entry.rows += 1;
        byPart.set(part.part_id, entry);
      }
    }
    const lines = Array.from(byPart.values()).map(
      (entry) => `${entry.label}${entry.rows > 1 ? ` (${entry.rows} nests)` : ''}`
    );
    const shown = lines.slice(0, 10);
    const more = lines.length - shown.length;
    return (
      `Each of these is an exact, unique find-number match on the unit's BOM. Confirming records you as the ` +
      `person who accepted them.\n\n${shown.join('\n')}${more > 0 ? `\n…and ${more} more` : ''}`
    );
  }, [rows]);

  const unitOptions: ComboBoxOption[] = useMemo(() => {
    const seen = new Set<number>();
    const options: ComboBoxOption[] = [];
    for (const unit of previewUnits(rows)) {
      seen.add(unit.part_id);
      options.push({ value: String(unit.part_id), label: nestPartUnitLabel(unit), group: 'Matched by job' });
    }
    for (const unit of assemblyUnits) {
      if (seen.has(unit.part_id)) continue;
      seen.add(unit.part_id);
      options.push({ value: String(unit.part_id), label: nestPartUnitLabel(unit), group: 'Assemblies' });
    }
    return options;
  }, [rows, assemblyUnits]);

  const lowConfidenceCount = rows.filter((r) => r.confidence === 'low').length;
  const runsNotReadCount = rows.filter(runsNotRead).length;
  const totalRuns = rows.reduce((sum, r) => sum + (Number(r.planned_runs) || 0), 0);
  // CONFIRMED ties only. This chip states that stock will move; counting an
  // unconfirmed suggestion in it would claim a deduction nobody agreed to.
  const tiedRowCount = rows.filter(isTied).length;
  const tiedSheetTotal = rows.reduce((sum, r) => (isTied(r) ? sum + rowSheetTotal(r) : sum), 0);

  /**
   * Rows that would import with NO material demand where a live tie exists
   * today — the nests whose tie the pre-fill refused, still un-repicked.
   *
   * Takes the rows to judge rather than reading `rows`, because the
   * accept-and-import path decides this about the ACCEPTED rows, which `rows`
   * does not hold yet at that instant.
   *
   * `isTied` and not `material_part_id != null`: an unconfirmed suggestion
   * serializes no tie, so a row still showing one is still on course to import
   * untied. It resolves the moment the suggestion is accepted, which is exactly
   * when the nest really does carry a tie again.
   */
  const unresolvedDroppedTies = (candidateRows: EditableRow[]): EditableRow[] =>
    droppedTies.size === 0 ? [] : candidateRows.filter((row) => droppedTies.has(row.source_file) && !isTied(row));

  const droppedTieRows = unresolvedDroppedTies(rows);

  const suggestedRowCount = rows.filter(isSuggested).length;
  // Suggested rows whose sheet will not cover this package. `none` and `short`
  // are both "the material is not there"; `unknown` is not — a failed stock read
  // must not be reported as a shortage.
  const suggestedShortCount = rows.filter((row) => {
    if (!isSuggested(row)) return false;
    const state = suggestedCandidate(row)?.stock_state;
    return state === 'short' || state === 'none';
  }).length;
  const suggestedTieLines = useMemo(
    () => rollUpSuggestedTies(rows, partsById, onHandByPart),
    [rows, partsById, onHandByPart]
  );

  /**
   * The last gate before the wire: import, or ask first if this click would
   * drop a live tie the planner never chose to drop.
   *
   * BOTH import entry points funnel through here — the plain Import click and
   * the accept-and-import confirm — so accepting suggestions cannot route round
   * the question. The suggestion dialog runs FIRST on purpose: accepting a
   * suggestion for an affected nest RESOLVES its drop, and asking about a tie
   * the planner is one click from replacing would be a confirm about nothing.
   *
   * WHY CONFIRM AT ALL, when the row already carries a notice. Because of what
   * this click does on the server: importing CANCELS the nest's live allocation
   * (`cancel_allocations_for_operations`) and writes no replacement, so an
   * affected nest comes back running with no material demand — silently, and
   * with no auto-reversal (invariant 6b). The row notice is the surface at the
   * moment of PICKING; this is the surface at the moment of COMMITTING, and on
   * a 40-row grid those are not the same moment or the same part of the screen.
   * It stays a confirm and never a block: a planner who genuinely wants these
   * nests untied must not be trapped in a wizard they cannot finish — the same
   * judgement `LaserNestManualModal` makes for the single-nest case.
   */
  const beginImport = (candidateRows: EditableRow[]) => {
    if (unresolvedDroppedTies(candidateRows).length > 0) {
      setError('');
      setPendingTieDropImport(candidateRows);
      return;
    }
    void submitImport(candidateRows);
  };

  /**
   * `pending` per the non-optimistic convention, so the dialog HOLDS while the
   * import is on the wire rather than vanishing into an ambiguous wait, and
   * closes only once the server has answered — on failure that lands the planner
   * back on the grid reading the error banner, which a dialog dismissed early
   * would have hidden behind itself.
   */
  const handleConfirmTieDropImport = () => {
    const rowsToImport = pendingTieDropImport;
    if (!rowsToImport) return;
    void submitImport(rowsToImport).finally(() => setPendingTieDropImport(null));
  };

  /**
   * Import. A package still holding suggestions routes through the accept
   * dialog first — the same one the "Accept N suggested" button opens — and
   * confirming there accepts AND imports in that one click.
   *
   * Deliberately NOT an error toast telling the planner to go accept first: the
   * suggestions are the expected state of a freshly previewed package, and
   * refusing the expected path is a dead end where one click was the point.
   */
  const handleImportClick = () => {
    const problem = validateRows(rows);
    if (problem) {
      setError(problem);
      return;
    }
    if (suggestedRowCount > 0) {
      setError('');
      setConfirmIntent('accept-and-import');
      return;
    }
    beginImport(rows);
  };

  const handleConfirmSuggestedTies = () => {
    const intent = confirmIntent;
    const accepted = acceptSuggestedTies(rows);
    setConfirmIntent(null);
    if (intent === 'accept-and-import') beginImport(accepted);
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      size={step === 'review' ? '7xl' : 'lg'}
      ariaLabelledBy="laser-nest-wizard-title"
      closeOnBackdrop={!loading}
    >
      <div className="space-y-4">
        <div>
          <h2 id="laser-nest-wizard-title" className="text-lg font-semibold text-fd-ink">
            Import laser nest package
          </h2>
          <p className="mt-1 text-sm text-fd-mute">
            {step === 'pick'
              ? 'Upload a ZIP package of nest report PDFs (or CNC program files), or a nest-report PDF — single or multi-page. We read the CNC number, material, and size from each sheet so you can review before importing.'
              : 'Review and correct each nest, then import. AI-extracted values are editable — verify low-confidence rows before importing. Picking a sheet part fills in that nest’s thickness and sheet size from the stock item.'}
            {workOrderId == null &&
              ' Importing creates a new draft laser cutting work order sized to the total sheet runs — no parent work order or part required. Release it when you want it on the floor.'}
            {releaseImmediately
              ? ' Release immediately puts the job on the floor with every nest ready to run. The WC picks let you spread them across lasers.'
              : ' The job stays a draft until you release it. The WC picks let you spread nests across lasers when it is released.'}
          </p>
        </div>

        {step === 'pick' && (
          <div className="space-y-3">
            <label className="block">
              <span className="text-xs font-medium text-fd-mute">ZIP package or nest-report PDF</span>
              <input
                key={fileInputKey}
                type="file"
                accept=".zip,.pdf"
                aria-label="ZIP package or nest-report PDF"
                onChange={(e) => {
                  setFile(e.target.files?.[0] || null);
                  setError('');
                }}
                className="mt-1 block w-full text-sm text-fd-body file:mr-3 file:rounded-none file:border-0 file:bg-fd-raised file:px-3 file:py-2 file:text-sm file:font-semibold file:text-fd-ink hover:file:bg-fd-line-bright"
              />
            </label>
            <label className="block">
              <span className="text-xs font-medium text-fd-mute">Or server folder path</span>
              <input
                type="text"
                value={sourcePath}
                aria-label="Server folder path"
                onChange={(e) => {
                  setSourcePath(e.target.value);
                  setError('');
                }}
                placeholder="/path/to/ermaksan/nest-folder"
                className="input mt-1 w-full"
              />
            </label>
            <p className="text-xs text-fd-faint">
              AI extraction runs on preview and can take a few seconds per sheet for large packages. A multi-page PDF is
              split into its individual nests automatically.
            </p>
          </div>
        )}

        {step === 'review' && (
          <div className="space-y-3">
            {/* Standalone dispatch strip: due date + package work center for the
                laser WO the import will create. Parented imports inherit the
                target WO's dates, so the strip stays standalone-only. */}
            {workOrderId == null && (
              <div className="flex flex-wrap items-end gap-x-4 gap-y-2 rounded-none border border-fd-line bg-fd-sunken px-3 py-2">
                <span className="pb-1.5 text-[11px] font-semibold uppercase tracking-wide text-fd-mute">Dispatch</span>
                <div>
                  <label htmlFor="nest-dispatch-due-date" className="block text-xs font-medium text-fd-mute">
                    Due date
                  </label>
                  <input
                    id="nest-dispatch-due-date"
                    type="date"
                    value={dispatchDueDate}
                    onChange={(e) => setDispatchDueDate(e.target.value)}
                    className="input mt-1 !py-1 text-sm"
                  />
                </div>
                <div>
                  <label htmlFor="nest-dispatch-work-center" className="block text-xs font-medium text-fd-mute">
                    Work center
                  </label>
                  <select
                    id="nest-dispatch-work-center"
                    value={dispatchWorkCenterId}
                    onChange={(e) => setDispatchWorkCenterId(e.target.value)}
                    className="input mt-1 !py-1 text-sm"
                  >
                    <option value="">(auto-detect)</option>
                    {workCenters.map((wc) => (
                      <option key={wc.id} value={String(wc.id)}>
                        {workCenterLabel(wc)}
                      </option>
                    ))}
                  </select>
                </div>
                <p className="basis-full text-xs text-fd-faint sm:basis-auto sm:pb-1.5">
                  Applies to the new laser work order; per-nest WC overrides win.
                </p>
              </div>
            )}

            {workOrderId == null && (
              <div
                className="flex flex-wrap items-end gap-x-4 gap-y-2 rounded-none border border-fd-line bg-fd-sunken px-3 py-2"
                data-testid="standalone-assembly-picker"
              >
                <span className="pb-1.5 text-[11px] font-semibold uppercase tracking-wide text-fd-mute">Assembly</span>
                <div className="min-w-[18rem] flex-1 sm:max-w-[26rem]">
                  <label htmlFor="nest-standalone-assembly" className="block text-xs font-medium text-fd-mute">
                    Assembly / unit
                  </label>
                  <div className="mt-1">
                    <ComboBox
                      id="nest-standalone-assembly"
                      ariaLabel="Assembly / unit"
                      options={unitOptions}
                      value={partsUnitId}
                      onChange={setPartsUnitId}
                      emptyOptionLabel="Pick the assembly"
                      placeholder="Pick the assembly this nest is cutting for"
                    />
                  </div>
                </div>
                <div>
                  <label htmlFor="nest-standalone-parent-wo" className="block text-xs font-medium text-fd-mute">
                    Parent assembly WO (optional)
                  </label>
                  <input
                    id="nest-standalone-parent-wo"
                    type="number"
                    min={1}
                    value={parentWorkOrderId}
                    onChange={(e) => setParentWorkOrderId(e.target.value)}
                    className="input mt-1 !py-1 text-sm"
                    placeholder="Work order id"
                  />
                </div>
                <p className="basis-full text-xs text-fd-faint">
                  Required when the PDF Job cannot be matched to an assembly. The parent link is optional and
                  does not change the laser job&apos;s part.
                </p>
              </div>
            )}

            {/* Package-level sheet-part default. Optional in every mode: an
                untied package imports exactly as it always has. */}
            {hasPicker && (
              <div className="flex flex-wrap items-end gap-x-4 gap-y-2 rounded-none border border-fd-line bg-fd-sunken px-3 py-2">
                <span className="pb-1.5 text-[11px] font-semibold uppercase tracking-wide text-fd-mute">Sheet</span>
                <div className="min-w-[18rem] flex-1 sm:max-w-[26rem]">
                  <label htmlFor="nest-package-material-part" className="block text-xs font-medium text-fd-mute">
                    Sheet part
                  </label>
                  <div className="mt-1">
                    <SheetPartPicker
                      id="nest-package-material-part"
                      ariaLabel="Sheet part"
                      parts={materials}
                      onHandByPart={onHandByPart}
                      extraOptions={pickerExtraOptions}
                      value={packageMaterialPartId}
                      onChange={setPackageMaterialPartId}
                    />
                  </div>
                </div>
                <div>
                  <label htmlFor="nest-package-qty-per-run" className="block text-xs font-medium text-fd-mute">
                    Sheets / run
                  </label>
                  <input
                    id="nest-package-qty-per-run"
                    type="number"
                    min={0}
                    step="any"
                    value={packageQtyPerRun}
                    onChange={(e) => setPackageQtyPerRun(e.target.value)}
                    className="input mt-1 w-24 !py-1 text-right text-sm tabular-nums"
                  />
                </div>
                <button
                  type="button"
                  onClick={applyPackageMaterial}
                  disabled={!packageMaterialPartId || rows.length === 0}
                  className="btn-secondary btn-sm mb-0.5"
                >
                  Apply to all rows
                </button>
                {/* The one-click path for a package the server matched. It sits
                    beside "Apply to all rows" because it is the same kind of
                    act — a bulk tie — and it opens the same rollup the Import
                    button does, so there is exactly one place to review them. */}
                {suggestedRowCount > 0 && (
                  <Button
                    variant="primary"
                    size="sm"
                    className="mb-0.5"
                    onClick={() => setConfirmIntent('accept')}
                    disabled={loading}
                  >
                    Accept {suggestedRowCount} suggested
                  </Button>
                )}
                <p className="basis-full text-xs text-fd-faint">
                  Optional. Stamps every row below — including its thickness and sheet size — and each row stays
                  editable. Tied sheets leave inventory when that nest&apos;s operation completes, not per run.
                </p>
              </div>
            )}

            {/* The nest PDFs' parts tables (PR 6): which parts each nest cuts. Shown only when a
                PDF carried one; a CNC-file package has nothing to review here. */}
            {partsRowsPresent && (
              <NestPartsUnitStrip
                unitOptions={unitOptions}
                unitPartId={partsUnitId}
                onUnitChange={setPartsUnitId}
                unitsText={partsUnitsText}
                onUnitsChange={setPartsUnitsText}
                counts={partsCounts}
                acceptCount={acceptableSuggested}
                onAcceptAll={() => setPartsAcceptAllOpen(true)}
                matching={partsMatching}
                matchError={partsMatchError}
                quantityWarnings={partsQuantityWarnings}
                disabled={loading}
              />
            )}

            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="rounded-none border border-fd-line bg-fd-sunken px-2 py-1 font-semibold text-fd-body">
                {rows.length} {rows.length === 1 ? 'nest' : 'nests'}
              </span>
              <span className="rounded-none border border-fd-line bg-fd-sunken px-2 py-1 font-semibold text-fd-body">
                {totalRuns} total runs
              </span>
              {packageMeta?.source_page_count != null && (
                <span className="rounded-none border border-fd-line bg-fd-sunken px-2 py-1 font-semibold text-fd-body">
                  {packageMeta.source_page_count} {packageMeta.source_page_count === 1 ? 'page' : 'pages'} →{' '}
                  {rows.length} {rows.length === 1 ? 'nest' : 'nests'}
                </span>
              )}
              {/* The run count is the one extracted field whose "not found" is
                  invisible in the value itself — the server floors it at 1. Say
                  so plainly rather than shipping 42 confident-looking 1s. */}
              {runsNotReadCount > 0 && (
                <span className="rounded-none border border-fd-amber/40 bg-fd-amber/10 px-2 py-1 font-semibold text-fd-amber">
                  {runsNotReadCount} {runsNotReadCount === 1 ? 'run count' : 'run counts'} not read — defaulted to 1
                </span>
              )}
              {lowConfidenceCount > 0 && (
                <span className="rounded-none border border-fd-red/40 bg-fd-red/10 px-2 py-1 font-semibold text-fd-red">
                  {lowConfidenceCount} low-confidence — double-check
                </span>
              )}
              {packageMeta?.segmentation_warning && (
                <span className="rounded-none border border-fd-amber/40 bg-fd-amber/10 px-2 py-1 font-semibold text-fd-amber">
                  {packageMeta.segmentation_warning}
                </span>
              )}
              {packageMeta != null && packageMeta.skipped_pages.length > 0 && (
                <span className="px-1 py-1 text-fd-mute">
                  Pages skipped as non-nest: {packageMeta.skipped_pages.join(', ')}
                </span>
              )}
              {/* A matched suggestion is a PROPOSAL sitting in the picker, so
                  the chip says what is still owed rather than reporting an
                  accomplishment. It clears the moment the ties are accepted —
                  as does the shortage chip below it, which is about the
                  suggestion set specifically. */}
              {suggestedRowCount > 0 && (
                <span className="rounded-none border border-fd-amber/40 bg-fd-amber/10 px-2 py-1 font-semibold text-fd-amber">
                  {suggestedRowCount} {suggestedRowCount === 1 ? 'sheet' : 'sheets'} matched — confirm before importing
                </span>
              )}
              {suggestedShortCount > 0 && (
                <span className="rounded-none border border-fd-amber/40 bg-fd-amber/10 px-2 py-1 font-semibold text-fd-amber">
                  {suggestedShortCount} suggested {suggestedShortCount === 1 ? 'sheet is' : 'sheets are'} short on stock
                </span>
              )}
              {/* Consumption fires when an OPERATION completes, never per run.
                  A laser WO holds one operation per nest, so each nest deducts its
                  own sheets as it closes — but reporting runs on a still-open nest
                  deducts nothing (an IN_PROGRESS operation is still reducible, and
                  consumption never auto-reverses). Do not drift this either way. */}
              {tiedRowCount > 0 && (
                <span className="rounded-none border border-fd-line bg-fd-sunken px-2 py-1 font-semibold text-fd-body">
                  {tiedRowCount} tied — {formatTieQty(tiedSheetTotal)} sheets deducted as each nest completes
                </span>
              )}
              {tiePrefillCount > 0 && (
                <span className="rounded-none border border-fd-blue/40 bg-fd-blue/10 px-2 py-1 font-semibold text-fd-blue">
                  {tiePrefillCount} existing {tiePrefillCount === 1 ? 'tie' : 'ties'} pre-filled — re-importing replaces
                  them
                </span>
              )}
              {/* The package-level half of the dropped-tie surface. It counts
                  only what is still UNRESOLVED, so it clears itself as the
                  planner re-picks and never nags about a nest they have already
                  fixed. Amber like the other "still owed" chips — this is not a
                  failure, it is work outstanding. */}
              {droppedTieRows.length > 0 && (
                <span className="rounded-none border border-fd-amber/40 bg-fd-amber/10 px-2 py-1 font-semibold text-fd-amber">
                  {droppedTieRows.length} {droppedTieRows.length === 1 ? 'nest' : 'nests'} lost a material tie — pick
                  the sheet, or {droppedTieRows.length === 1 ? 'it imports' : 'they import'} untied
                </span>
              )}
            </div>

            {/* Both axes scroll: vertical for the row count, horizontal because
                the grid keeps its declared column widths instead of squeezing
                them. The Source column is sticky so a row stays identifiable
                once it is scrolled sideways. */}
            <div className="max-h-[58vh] overflow-auto border border-fd-line">
              <table className="w-full table-fixed border-collapse" style={{ minWidth: TABLE_MIN_WIDTH }}>
                <colgroup>
                  {COLUMN_WIDTHS.map((width, i) => (
                    <col key={i} style={{ width }} />
                  ))}
                </colgroup>
                <thead className="sticky top-0 z-20 bg-fd-panel">
                  <tr className="border-b border-fd-line">
                    <th className={`${TH} sticky left-0 z-30 bg-fd-panel`}>Source</th>
                    <th className={TH}>CNC #</th>
                    <th className={`${TH} border-l border-fd-line`}>Sheet part</th>
                    <th className={TH}>Material</th>
                    <th className={TH}>Thickness</th>
                    <th className={TH}>Sheet size</th>
                    <th className={`${TH} border-l border-fd-line text-right`}>Sheets/run</th>
                    <th className={`${TH} text-right`}>Runs</th>
                    <th className={`${TH} border-l border-fd-line`}>WC</th>
                    <th className={TH} aria-label="Remove" />
                  </tr>
                </thead>
                <tbody>
                  {rows.length === 0 && (
                    <tr>
                      <td colSpan={10} className="px-3 py-6 text-center text-sm text-fd-mute">
                        No nests left to import. Re-preview a package or close.
                      </td>
                    </tr>
                  )}
                  {rows.map((row, index) => {
                    const badge = row.confidence ? CONFIDENCE_BADGE[row.confidence] : null;
                    // Per-field verify state: amber highlight + "verify" affordance
                    // until the planner edits the field.
                    const verify = {
                      cnc_number: fieldNeedsVerify(row, 'cnc_number'),
                      material: fieldNeedsVerify(row, 'material'),
                      thickness: fieldNeedsVerify(row, 'thickness'),
                      sheet_size: fieldNeedsVerify(row, 'sheet_size'),
                      planned_runs: fieldNeedsVerify(row, 'planned_runs'),
                    };
                    const verifyLabel = (base: string, needsVerify: boolean) =>
                      needsVerify ? `${base} — low confidence, verify` : base;
                    const pageRange =
                      row.source_pages && row.source_pages.length > 0 ? formatPageRange(row.source_pages) : null;
                    const tiedPart = row.material_part_id != null ? partsById.get(row.material_part_id) : undefined;

                    // A spec cell sourced from the tied part: derived styling wins
                    // over the amber verify highlight, because the field is no
                    // longer an unverified AI read — a human named the stock it
                    // came from.
                    const specCell = (field: SpecField, needsVerify: boolean) => {
                      const derived = row.derived[field];
                      if (!derived) {
                        return {
                          className: needsVerify ? CELL_INPUT_VERIFY : CELL_INPUT,
                          title: needsVerify ? 'Low confidence — verify' : undefined,
                          diverged: false,
                        };
                      }
                      const partLabel = tiedPart ? sheetPartOptionLabel(tiedPart) : 'the tied sheet part';
                      const diverged = specDiverged(field, derived.replaced, derived.value);
                      return {
                        className: CELL_INPUT_DERIVED,
                        title: diverged
                          ? `From ${partLabel}. The nest report was read as "${derived.replaced}" — check that the right sheet part is tied.`
                          : `From ${partLabel}.`,
                        diverged,
                      };
                    };
                    const thicknessCell = specCell('thickness', verify.thickness);
                    const sheetSizeCell = specCell('sheet_size', verify.sheet_size);

                    // A pre-filled proposal, and what the server said about it.
                    // The reason rides on a marker beside the picker and the
                    // diagnostic on the cell, so an ambiguous row explains its
                    // own shortlist without costing a column.
                    const suggested = isSuggested(row);
                    const suggestion = row.sheet_suggestion;
                    const suggestionReason = suggestion?.candidates[0]?.reason ?? null;
                    const cellTitle = suggestionTitle(suggestion);
                    // The shortlist is pinned to the top of THIS row's picker, so
                    // an unresolved nest is a two-option decision instead of a
                    // search through the whole catalog. Only for rows the server
                    // actually left open: a matched row's picker is already filled.
                    const rowShortlist =
                      suggestion && suggestion.status === 'ambiguous' ? shortlistOptions(suggestion) : NO_SHORTLIST;
                    // The tie this nest holds TODAY that could not be carried
                    // across, while the row is still on course to import untied.
                    // Cleared by a committed pick, because at that point the
                    // nest has a tie again and the notice would be describing
                    // history. See `DroppedTiesBySource`.
                    const droppedTie = isTied(row) ? undefined : droppedTies.get(row.source_file);
                    const droppedTieNoticeId = `${noticeIdPrefix}-dropped-tie-${index}`;

                    const partsOpen = expandedParts.has(row.source_file);
                    const partsPanelId = `${noticeIdPrefix}-parts-${index}`;
                    const partsSourceLabel = pageRange ?? row.source_file;
                    return (
                      <React.Fragment key={row.source_file}>
                      <tr className="border-b border-fd-line align-top">
                        <td className="sticky left-0 z-10 bg-fd-panel px-2 py-2 text-xs text-fd-mute">
                          {/* For PDF uploads the generated file name is noise — show the
                              page range and keep the file name as the tooltip. */}
                          <span className="block truncate font-medium text-fd-body" title={row.source_file}>
                            {pageRange ?? row.source_file}
                          </span>
                          {row.cnc_file_name && (
                            <span className="block truncate text-fd-faint" title={row.cnc_file_name}>
                              {row.cnc_file_name}
                            </span>
                          )}
                          {/* Confidence and the extraction warning are metadata
                              about the row, not editable fields — they live with
                              the row's identity instead of costing two columns
                              the data fields need. */}
                          {(badge || row.warning) && (
                            <span className="mt-1 inline-flex items-center gap-1">
                              {badge && (
                                <span
                                  className={`rounded-none border px-1 py-0.5 text-[10px] font-semibold uppercase ${badge.className}`}
                                  title={`Extraction confidence: ${badge.label}`}
                                >
                                  {badge.label}
                                </span>
                              )}
                              {row.warning && (
                                <span
                                  role="img"
                                  aria-label={`Warning for ${row.source_file}: ${row.warning}`}
                                  title={row.warning}
                                  className="inline-flex cursor-help text-fd-amber"
                                >
                                  <ExclamationTriangleIcon className="h-3.5 w-3.5" aria-hidden="true" />
                                </span>
                              )}
                            </span>
                          )}
                          {canOfferAiRead(row.parts_table) && file != null && (
                            <NestPartsAiReadButton
                              sourceLabel={partsSourceLabel}
                              reading={aiReading.has(row.source_file)}
                              error={aiReadErrors[row.source_file] ?? null}
                              disabled={loading}
                              onRead={() => void readNestPartsWithAi(row.source_file)}
                            />
                          )}
                          {isAiReadTable(row.parts_table) && !hasPartsTable(row) && (
                            <span className="mt-1 block text-[11px] text-fd-mute" data-testid="nest-parts-ai-empty">
                              AI read found no parts table — pick its parts later.
                            </span>
                          )}
                          {hasPartsTable(row) && (
                            <NestPartsToggle
                              parts={row.parts}
                              expanded={partsOpen}
                              controls={partsPanelId}
                              sourceLabel={partsSourceLabel}
                              onToggle={() => toggleNestParts(row.source_file)}
                            />
                          )}
                          {hasPartsTable(row) && isAiReadTable(row.parts_table) && <AiReadTag className="ml-1" />}
                          {row.parts_table?.cnc_mismatch && (
                            <span
                              data-testid="nest-parts-cnc-mismatch"
                              className="mt-1 block text-[11px] font-semibold text-fd-amber"
                              title={row.parts_table.warnings[0] ?? undefined}
                            >
                              Report prints CNC {row.parts_table.cnc_number} — check
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-2">
                          <input
                            type="text"
                            value={row.cnc_number}
                            onChange={(e) => updateField(index, 'cnc_number', e.target.value)}
                            className={`${verify.cnc_number ? CELL_INPUT_VERIFY : CELL_INPUT} font-mono tracking-tight`}
                            aria-label={verifyLabel(`CNC number for ${row.source_file}`, verify.cnc_number)}
                            title={verify.cnc_number ? 'Low confidence — verify' : row.cnc_number}
                          />
                        </td>
                        <td className="border-l border-fd-line px-2 py-2">
                          {/* The blue hairline marks a value the wizard put
                              there rather than the planner — the same visual
                              contract the derived spec cells hold. It sits on a
                              wrapper, not on the combobox input, so it cannot
                              fight the input's own focus/border styling. */}
                          <div
                            className={`flex items-center gap-1 ${
                              suggested ? 'border-l-2 border-fd-blue/70 pl-1.5' : ''
                            }`}
                            title={cellTitle}
                          >
                            <div className="min-w-0 flex-1">
                              <SheetPartPicker
                                ariaLabel={`Sheet part for ${row.source_file}`}
                                parts={materials}
                                onHandByPart={onHandByPart}
                                extraOptions={pickerExtraOptions}
                                priorityOptions={rowShortlist}
                                value={row.material_part_id != null ? String(row.material_part_id) : ''}
                                onChange={(value) => updateRowMaterialPart(index, value)}
                                disabled={!hasPicker}
                                ariaDescribedBy={droppedTie ? droppedTieNoticeId : undefined}
                              />
                            </div>
                            {suggested && (
                              // aria-hidden: the count and the call to confirm
                              // are announced by the chip above the grid, and
                              // the picker keeps its stable accessible name.
                              <span
                                aria-hidden="true"
                                title={suggestionReason ?? 'Suggested — confirm before importing'}
                                className="shrink-0 text-fd-blue"
                              >
                                <SparklesIcon className="h-3.5 w-3.5" />
                              </span>
                            )}
                          </div>
                          {/* THE PERSISTENT half of the dropped-tie surface, at
                              the row it is about and beside the control that
                              fixes it. The load-time toast is gone in seconds
                              and several wizard steps before Import; this stays
                              for as long as the condition does. Wired as the
                              picker's description so a screen reader reads it
                              with the field rather than only once, at load, and
                              given no `role="alert"` — the toast already
                              interrupted, and a live region per row would
                              announce the same fact forty times. */}
                          {droppedTie && (
                            <p id={droppedTieNoticeId} className="mt-1 text-[11px] leading-snug text-fd-amber">
                              Tied to {droppedTie}, a part the shop produces rather than stock material, so it cannot be
                              offered here. Pick the sheet this nest really cuts — importing it blank removes the tie,
                              and an untied nest never deducts stock.
                            </p>
                          )}
                        </td>
                        <td className="px-2 py-2">
                          <input
                            type="text"
                            value={row.material}
                            onChange={(e) => updateField(index, 'material', e.target.value)}
                            className={verify.material ? CELL_INPUT_VERIFY : CELL_INPUT}
                            aria-label={verifyLabel(`Material for ${row.source_file}`, verify.material)}
                            title={verify.material ? 'Low confidence — verify' : undefined}
                          />
                        </td>
                        <td className="px-2 py-2">
                          <div className="relative">
                            <input
                              type="text"
                              value={row.thickness}
                              onChange={(e) => updateField(index, 'thickness', e.target.value)}
                              className={`${thicknessCell.className} ${row.derived.thickness ? 'pr-6' : ''}`}
                              // The verify suffix is suppressed once the value
                              // comes from the tied part, matching what the
                              // derived styling already tells a sighted user.
                              // Announcing "low confidence, verify" on a field
                              // a human sourced from named stock is the two
                              // channels contradicting each other.
                              aria-label={verifyLabel(
                                `Thickness for ${row.source_file}`,
                                verify.thickness && !row.derived.thickness
                              )}
                              title={thicknessCell.title}
                            />
                            {row.derived.thickness && (
                              <LinkIcon
                                className={`pointer-events-none absolute right-1.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 ${
                                  thicknessCell.diverged ? 'text-fd-amber' : 'text-fd-blue'
                                }`}
                                aria-hidden="true"
                              />
                            )}
                          </div>
                        </td>
                        <td className="px-2 py-2">
                          <div className="relative">
                            <input
                              type="text"
                              value={row.sheet_size}
                              onChange={(e) => updateField(index, 'sheet_size', e.target.value)}
                              className={`${sheetSizeCell.className} ${row.derived.sheet_size ? 'pr-6' : ''}`}
                              aria-label={verifyLabel(
                                `Sheet size for ${row.source_file}`,
                                verify.sheet_size && !row.derived.sheet_size
                              )}
                              title={sheetSizeCell.title}
                            />
                            {row.derived.sheet_size && (
                              <LinkIcon
                                className={`pointer-events-none absolute right-1.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 ${
                                  sheetSizeCell.diverged ? 'text-fd-amber' : 'text-fd-blue'
                                }`}
                                aria-hidden="true"
                              />
                            )}
                          </div>
                        </td>
                        <td className="border-l border-fd-line px-2 py-2">
                          <input
                            type="number"
                            min={0}
                            step="any"
                            value={row.qty_per_run}
                            onChange={(e) => updateRowQtyPerRun(index, e.target.value)}
                            // Enabled by a CONFIRMED tie only. A suggestion has
                            // no quantity to tune yet — there is nothing to
                            // consume until someone stands behind the part.
                            disabled={!isTied(row)}
                            className={`${CELL_INPUT} text-right tabular-nums disabled:opacity-50`}
                            aria-label={`Sheets per run for ${row.source_file}`}
                          />
                        </td>
                        <td className="px-2 py-2">
                          <input
                            type="number"
                            min={1}
                            step={1}
                            value={row.planned_runs}
                            onChange={(e) => updateField(index, 'planned_runs', e.target.value)}
                            className={`${verify.planned_runs ? CELL_INPUT_VERIFY : CELL_INPUT} text-right tabular-nums`}
                            aria-label={verifyLabel(`Runs for ${row.source_file}`, verify.planned_runs)}
                            title={
                              runsNotRead(row)
                                ? 'No run count was found on this sheet — defaulted to 1. Verify against the nest report.'
                                : verify.planned_runs
                                  ? 'Low confidence — verify'
                                  : undefined
                            }
                          />
                        </td>
                        <td className="border-l border-fd-line px-2 py-2">
                          <select
                            value={row.work_center_id != null ? String(row.work_center_id) : ''}
                            onChange={(e) => updateRowWorkCenter(index, e.target.value)}
                            className={CELL_INPUT}
                            aria-label={`Work center for ${row.source_file}`}
                          >
                            <option value="">package default</option>
                            {workCenters.map((wc) => (
                              <option key={wc.id} value={String(wc.id)}>
                                {workCenterLabel(wc)}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td className="px-2 py-2 text-right">
                          <button
                            type="button"
                            onClick={() => removeRow(index)}
                            className="text-fd-mute hover:text-fd-red"
                            aria-label={`Remove ${row.source_file}`}
                            title={`Remove ${row.source_file}`}
                          >
                            <TrashIcon className="h-4 w-4" aria-hidden="true" />
                          </button>
                        </td>
                      </tr>
                      {partsOpen && row.parts_table && (
                        <tr className="border-b border-fd-line">
                          <td colSpan={10} className="p-0">
                            <NestPartsSubTable
                              id={partsPanelId}
                              sourceLabel={partsSourceLabel}
                              table={row.parts_table}
                              parts={row.parts}
                              unitLines={
                                row.parts_table.unit ? (unitLinesById.get(row.parts_table.unit.part_id) ?? []) : []
                              }
                              onPick={(rowIndex, partId) => pickNestPart(row.source_file, rowIndex, partId)}
                              onAccept={(rowIndex) => acceptNestPart(row.source_file, rowIndex)}
                              onAcceptAll={() => updateRowParts(row.source_file, acceptSuggestedParts)}
                            />
                          </td>
                        </tr>
                      )}
                      </React.Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {error && (
          <div className="rounded border border-fd-red/40 bg-fd-red/10 px-3 py-2 text-sm text-fd-red">{error}</div>
        )}

        <div className="flex items-center justify-between gap-2 pt-2">
          <div>
            {step === 'review' && (
              <button
                type="button"
                onClick={() => {
                  setStep('pick');
                  setError('');
                  // The rollup describes the grid that is going away.
                  setConfirmIntent(null);
                }}
                disabled={loading}
                className="btn-ghost btn-sm"
              >
                Back
              </button>
            )}
          </div>
          <div className="flex items-center gap-2">
            <label className="mr-2 flex items-center gap-2 text-sm text-fd-body">
              <input
                type="checkbox"
                checked={releaseImmediately}
                disabled={loading}
                onChange={event => setReleaseImmediately(event.target.checked)}
              />
              Release immediately
            </label>
            <button type="button" onClick={onClose} disabled={loading} className="btn-secondary">
              Cancel
            </button>
            {step === 'pick' ? (
              <button type="button" onClick={handlePreview} disabled={loading || !hasInput} className="btn-primary">
                {loading ? 'Extracting…' : 'Preview'}
              </button>
            ) : (
              <button
                type="button"
                onClick={handleImportClick}
                disabled={loading || rows.length === 0}
                className="btn-primary"
              >
                {loading ? 'Importing…' : `Import ${rows.length} ${rows.length === 1 ? 'nest' : 'nests'}`}
              </button>
            )}
          </div>
        </div>

        {/* One dialog, two entry points. Rolled up BY DISTINCT PART, because 42
            identical dropdowns are not reviewable and two lines are. `pending`
            per the non-optimistic convention: the accept-and-import path is
            server-gated, so while it is in flight the confirm spins, Cancel is
            refused, and the dialog cannot be dismissed out from under it. */}
        <ConfirmDialog
          open={confirmIntent !== null}
          variant="warning"
          title={`Accept ${suggestedRowCount} suggested sheet ${suggestedRowCount === 1 ? 'tie' : 'ties'}?`}
          message={suggestedTieRollupMessage(suggestedTieLines)}
          confirmLabel={confirmIntent === 'accept-and-import' ? 'Accept & import' : 'Accept ties'}
          pending={loading}
          onConfirm={handleConfirmSuggestedTies}
          onCancel={() => setConfirmIntent(null)}
        />

        {/* Accept every exact find-number match in the package, rolled up by distinct part. A
            client-side commitment only: nothing is written until Import. */}
        <ConfirmDialog
          open={partsAcceptAllOpen && acceptableSuggested > 0}
          variant="warning"
          title={`Confirm ${acceptableSuggested} exact part ${acceptableSuggested === 1 ? 'match' : 'matches'}?`}
          message={partsAcceptAllMessage}
          confirmLabel="Confirm matches"
          onConfirm={handleConfirmAcceptAllParts}
          onCancel={() => setPartsAcceptAllOpen(false)}
        />

        {/* The COMMIT-moment half of the dropped-tie surface. Importing cancels
            the live allocation on the server and writes nothing back, so this
            names the nests, says what they lose, and offers the way out — it is
            a confirm, never a block. Listed BY NEST rather than rolled up by
            part: the remedy is per-row (go and pick in that row's picker), so a
            count would send the planner hunting.

            `open` takes both terms so the dialog cannot outlive its subject: a
            re-pick made from underneath it (or a reset) empties
            `droppedTieRows`, and there would be nothing left to describe. */}
        <ConfirmDialog
          open={pendingTieDropImport !== null && droppedTieRows.length > 0}
          variant="warning"
          title={`Import ${droppedTieRows.length} ${droppedTieRows.length === 1 ? 'nest' : 'nests'} with no material tie?`}
          message={droppedTieImportMessage(droppedTieRows, droppedTies)}
          confirmLabel="Import untied"
          cancelLabel="Go back and pick"
          pending={loading}
          onConfirm={handleConfirmTieDropImport}
          onCancel={() => setPendingTieDropImport(null)}
        />
      </div>
    </Modal>
  );
}
