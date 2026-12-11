/**
 * The import wizard's review of each nest PDF's PARTS TABLE (PR 6, migration 143).
 *
 * A nest report prints one row per DXF the program cuts. The server reads that table from the
 * PDF's text layer (never by AI) and proposes, per row, the unit BOM line it cuts — by find
 * number only, and only on an exact, unique hit. Everything else comes back unmatched for a
 * planner pick. Nothing here guesses: the picker offers the matcher's candidates and the unit's
 * BOM lines, and the planner chooses.
 *
 * PROPOSAL VS COMMITMENT, the same vocabulary the sheet tie uses (`TieSource`):
 *
 *  - `none`      — no part (the server left it unmatched).
 *  - `suggested` — the server proposed an exact find-number hit. NOT a confirmation: it is sent
 *    as no decision, and the server stores it `proposed`, where it waits on the Unmatched nest
 *    parts worklist for a person to confirm.
 *  - `accepted`  — the planner confirmed the server's proposal (row or "accept all").
 *  - `picked`    — the planner chose the part themselves.
 *  - `cleared`   — the planner emptied the row on purpose: stored unmatched, never re-proposed.
 *
 * `accepted` / `picked` serialize as `{part_id, confirm: true}`; `cleared` as `{part_id: null}`;
 * `none` / `suggested` serialize nothing, so the server keeps its own proposal.
 *
 * The quantity cross-check (Total ÷ units vs the BOM's qty per unit) runs only when the planner
 * types a unit count (owner decision Q2: blank skips it) and is ALWAYS an amber chip, never a block.
 *
 * AI FALLBACK (PR 6d). A PDF with no text layer (a scan) has no table for the text read to find.
 * For exactly that case — and only on the planner's click, never on upload — "Read with AI" asks the
 * server to read the table from the page image (egress-gated: a company with AI reading off gets the
 * server's refusal, shown verbatim). The AI only READS TEXT: its rows go through the same find-number
 * matcher, so they come back `proposed` or `unmatched` exactly like a text read's and are tagged
 * "AI read". They import as PROPOSALS ONLY (the server refuses a confirmed AI row): the sub-table is
 * read-only for them, and a person confirms each one afterwards on the Unmatched nest parts worklist.
 * The button is non-optimistic (a loading state; the table appears only from the server's answer).
 */

import React, { useId } from 'react';
import { CheckIcon, ChevronDownIcon, ChevronRightIcon, ExclamationTriangleIcon } from '@heroicons/react/24/outline';
import { ComboBox, type ComboBoxOption } from '../ui/ComboBox';
import { LoadingButton } from '../ui/LoadingButton';
import type { BOMItem } from '../../types/engineering';
import type {
  LaserNestImportPartDecision,
  NestPartCandidate,
  NestPartRowPreview,
  NestPartsTablePreview,
  NestPartUnit,
} from '../../types/nestParts';

export type PartPickSource = 'none' | 'cleared' | 'suggested' | 'accepted' | 'picked';

export interface EditableNestPart {
  row: NestPartRowPreview;
  part_id: number | null;
  source: PartPickSource;
}

/** Why a row is unmatched, in words. The server owns the vocabulary; unknown codes fall back. */
const REASON_TEXT: Record<string, string> = {
  no_unit: 'No unit picked',
  no_find_number: 'No find # in the reference',
  not_on_bom: 'Find # not on the unit BOM',
  ambiguous: 'Find # appears more than once on the BOM',
  splice_pieces: 'Splice: pick the piece',
  maybe_truncated: 'Reference may be cut off',
};

const FLAG_TEXT: Record<string, string> = {
  not_laser_cut: 'Not laser-cut on the BOM',
  dash_prefixed: 'Leading dash dropped',
  maybe_truncated: 'Reference may be cut off',
};

export function nestPartReasonText(reason: string | null | undefined): string {
  if (!reason) return 'Unmatched';
  return REASON_TEXT[reason] ?? reason.replace(/_/g, ' ');
}

export function nestPartFlagText(flag: string): string | null {
  return FLAG_TEXT[flag] ?? null;
}

/** Minimal table shape the AI helpers need (shared by the import and backfill table types). */
interface AiReadableTable {
  text_found: boolean;
  rows: ReadonlyArray<unknown>;
  source?: string | null;
}

/** The table came from the explicit AI read (PR 6d), not the PDF's text layer. */
export function isAiReadTable(table: { source?: string | null } | null | undefined): boolean {
  return table?.source === 'ai';
}

/**
 * Offer "Read with AI" only where the text read had nothing to work with: a PDF with NO text layer
 * whose read found no rows, and not already AI-read. A text PDF never offers it (the server refuses
 * an AI read of a PDF with a text layer, too).
 */
export function canOfferAiRead(table: AiReadableTable | null | undefined): boolean {
  return table != null && !table.text_found && table.rows.length === 0 && !isAiReadTable(table);
}

/** Stamp an AI read's table as such, whatever the server echoed, so its rows render the tag. */
export function markAiRead<T extends { source?: string | null; rows: Array<{ match_source?: string | null }> }>(
  table: T
): T {
  return { ...table, source: 'ai', rows: table.rows.map(row => ({ ...row, match_source: row.match_source ?? 'ai' })) };
}

/** The "AI read" tag on an AI-read table / row. */
export function AiReadTag({ className = '' }: { className?: string }) {
  return (
    <span
      data-testid="nest-parts-ai-tag"
      title="Read by AI from a PDF with no text layer. Check each row against the PDF before confirming."
      className={`inline-block rounded-none border border-fd-blue/40 bg-fd-blue/10 px-1 py-0.5 text-[10px] font-semibold uppercase text-fd-blue ${className}`}
    >
      AI read
    </span>
  );
}

/**
 * The explicit "Read with AI" action for a text-less nest PDF. Non-optimistic: a loading state while
 * the server reads, and its refusal (`error`, already the server's own words) shown under the button.
 */
export function NestPartsAiReadButton({
  sourceLabel,
  reading,
  error,
  disabled,
  onRead,
}: {
  sourceLabel: string;
  reading: boolean;
  error: string | null;
  disabled?: boolean;
  onRead: () => void;
}) {
  return (
    <span className="mt-1 block" data-testid="nest-parts-ai-read">
      <span className="block text-[11px] text-fd-mute">No text layer — parts table not read.</span>
      <LoadingButton
        type="button"
        variant="secondary"
        size="sm"
        loading={reading}
        loadingText="Reading with AI…"
        disabled={disabled}
        onClick={onRead}
        aria-label={`Read the parts table of ${sourceLabel} with AI`}
        className="mt-0.5 !px-2 !py-0.5 !text-[11px]"
      >
        Read with AI
      </LoadingButton>
      {error && (
        <span role="alert" className="mt-0.5 block text-[11px] text-fd-red">
          {error}
        </span>
      )}
    </span>
  );
}

/** Seed the editable rows from a preview table: an exact hit is a SUGGESTION, nothing more. */
export function toEditableParts(table: NestPartsTablePreview | null | undefined): EditableNestPart[] {
  if (!table) return [];
  return table.rows.map(row => {
    const proposed = row.status === 'proposed' && row.part_id != null;
    return { row, part_id: proposed ? (row.part_id as number) : null, source: proposed ? 'suggested' : 'none' };
  });
}

/**
 * Fold a re-match into the rows the planner is editing. A decision the planner made
 * (`accepted` / `picked` / `cleared`) survives only when the unit is unchanged — a different
 * unit is a different BOM, so its find numbers name different parts.
 */
export function mergeRematchedParts(
  previous: EditableNestPart[],
  table: NestPartsTablePreview,
  unitUnchanged: boolean
): EditableNestPart[] {
  const fresh = toEditableParts(table);
  if (!unitUnchanged) return fresh;
  const before = new Map(previous.map(part => [part.row.row_index, part]));
  return fresh.map(part => {
    const prior = before.get(part.row.row_index);
    if (prior && (prior.source === 'accepted' || prior.source === 'picked' || prior.source === 'cleared')) {
      return { ...part, part_id: prior.part_id, source: prior.source };
    }
    return part;
  });
}

/** The decisions the import sends. Only a person's choices; a suggestion is sent as nothing. */
export function partDecisions(parts: EditableNestPart[]): LaserNestImportPartDecision[] {
  const decisions: LaserNestImportPartDecision[] = [];
  for (const part of parts) {
    if ((part.source === 'accepted' || part.source === 'picked') && part.part_id != null) {
      decisions.push({ row_index: part.row.row_index, part_id: part.part_id, confirm: true });
    } else if (part.source === 'cleared') {
      decisions.push({ row_index: part.row.row_index, part_id: null, confirm: false });
    }
  }
  return decisions;
}

export function isConfirmedPart(part: EditableNestPart): boolean {
  return (part.source === 'accepted' || part.source === 'picked') && part.part_id != null;
}

export interface NestPartsCounts {
  total: number;
  confirmed: number;
  suggested: number;
  unmatched: number;
}

export function countNestParts(parts: EditableNestPart[]): NestPartsCounts {
  let confirmed = 0;
  let suggested = 0;
  let unmatched = 0;
  for (const part of parts) {
    if (isConfirmedPart(part)) confirmed += 1;
    else if (part.source === 'suggested') suggested += 1;
    else unmatched += 1;
  }
  return { total: parts.length, confirmed, suggested, unmatched };
}

/** Accept every exact-match suggestion; nothing else changes. (Never called on an AI-read table.) */
export function acceptSuggestedParts(parts: EditableNestPart[]): EditableNestPart[] {
  return parts.map(part => (part.source === 'suggested' ? { ...part, source: 'accepted' } : part));
}

/** "ZZ-100-TEST-A — Unit name" for a unit. */
export function nestPartUnitLabel(unit: NestPartUnit): string {
  return (
    [unit.drawing_number || unit.part_number, unit.part_name].filter(Boolean).join(' — ') || `Part ${unit.part_id}`
  );
}

function candidateLabel(candidate: {
  find_number?: string | null;
  part_number?: string | null;
  part_name?: string | null;
}) {
  return [candidate.find_number ? `#${candidate.find_number}` : null, candidate.part_number, candidate.part_name]
    .filter(Boolean)
    .join(' — ');
}

/** A BOM line as a picker candidate (the same shape the matcher sends). */
export function bomLineCandidate(line: BOMItem): NestPartCandidate | null {
  if (!line.component_part_id) return null;
  return {
    bom_item_id: line.id,
    part_id: line.component_part_id,
    part_number: line.component_part?.part_number ?? null,
    part_name: line.component_part?.name ?? null,
    find_number: line.find_number ?? null,
    quantity_per_unit: line.quantity,
  };
}

/** The options a row's picker offers: the row's own candidates first, then every unit BOM line. */
function pickerOptions(
  part: EditableNestPart,
  unitLines: NestPartCandidate[]
): Array<{ value: string; label: string }> {
  const seen = new Set<number>();
  const options: Array<{ value: string; label: string }> = [];
  const add = (candidate: {
    part_id: number;
    find_number?: string | null;
    part_number?: string | null;
    part_name?: string | null;
  }) => {
    if (seen.has(candidate.part_id)) return;
    seen.add(candidate.part_id);
    options.push({ value: String(candidate.part_id), label: candidateLabel(candidate) || `Part ${candidate.part_id}` });
  };
  // The current value is always pinned, so a filter can never blank a filled row.
  if (part.part_id != null) {
    add({
      part_id: part.part_id,
      find_number: part.row.find_number,
      part_number: part.row.part_id === part.part_id ? part.row.part_number : undefined,
      part_name: part.row.part_id === part.part_id ? part.row.part_name : undefined,
    });
  }
  part.row.candidates.forEach(add);
  unitLines.forEach(add);
  return options;
}

const SOURCE_CHIP: Record<PartPickSource, { label: string; className: string }> = {
  none: { label: 'Unmatched', className: 'border-fd-line bg-fd-sunken text-fd-mute' },
  cleared: { label: 'Cleared', className: 'border-fd-line bg-fd-sunken text-fd-mute' },
  suggested: { label: 'Exact match', className: 'border-fd-amber/40 bg-fd-amber/10 text-fd-amber' },
  accepted: { label: 'Confirmed', className: 'border-fd-green/40 bg-fd-green/10 text-fd-green' },
  picked: { label: 'Picked', className: 'border-fd-green/40 bg-fd-green/10 text-fd-green' },
};

/** The collapsed nest row's toggle: "7 parts · 2 unmatched". */
export function NestPartsToggle({
  parts,
  expanded,
  controls,
  sourceLabel,
  onToggle,
}: {
  parts: EditableNestPart[];
  expanded: boolean;
  controls: string;
  sourceLabel: string;
  onToggle: () => void;
}) {
  const counts = countNestParts(parts);
  const open = counts.unmatched + counts.suggested;
  const Icon = expanded ? ChevronDownIcon : ChevronRightIcon;
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={expanded}
      aria-controls={controls}
      aria-label={`${expanded ? 'Hide' : 'Show'} parts for ${sourceLabel}`}
      data-testid="nest-parts-toggle"
      className={`mt-1 inline-flex items-center gap-1 rounded-none border px-1.5 py-0.5 text-[11px] font-semibold ${
        open > 0 ? 'border-fd-amber/40 bg-fd-amber/10 text-fd-amber' : 'border-fd-green/40 bg-fd-green/10 text-fd-green'
      }`}
    >
      <Icon className="h-3 w-3" aria-hidden="true" />
      {counts.total} {counts.total === 1 ? 'part' : 'parts'}
      {counts.unmatched > 0 && ` · ${counts.unmatched} unmatched`}
      {counts.suggested > 0 && ` · ${counts.suggested} to confirm`}
    </button>
  );
}

/** The expanded per-nest sub-table: one row per parts-table row, each with a part picker. */
export function NestPartsSubTable({
  id,
  sourceLabel,
  table,
  parts,
  unitLines,
  onPick,
  onAccept,
  onAcceptAll,
}: {
  id: string;
  sourceLabel: string;
  table: NestPartsTablePreview;
  parts: EditableNestPart[];
  /** The resolved unit's BOM lines, as candidates (empty until loaded, or when no unit). */
  unitLines: NestPartCandidate[];
  onPick: (rowIndex: number, partId: number | null) => void;
  onAccept: (rowIndex: number) => void;
  onAcceptAll: () => void;
}) {
  const counts = countNestParts(parts);
  const pickerIdBase = useId();
  // AI rows import as proposals only: nothing here can confirm, pick or clear them.
  const aiRead = isAiReadTable(table);
  return (
    <div
      id={id}
      data-testid="nest-parts-subtable"
      className="space-y-2 border-l-2 border-fd-blue/40 bg-fd-sunken/40 px-3 py-2"
    >
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="font-semibold uppercase tracking-wide text-fd-mute">Parts cut</span>
        {isAiReadTable(table) && <AiReadTag />}
        {table.job && (
          <span className="font-mono text-fd-body" title="The Job printed on the nest report">
            Job {table.job}
          </span>
        )}
        {table.unit ? (
          <span className="text-fd-body">Unit {nestPartUnitLabel(table.unit)}</span>
        ) : (
          <span className="text-fd-amber">No unit — pick one above</span>
        )}
        {counts.suggested > 0 && !aiRead && (
          <button type="button" className="btn-secondary btn-sm" onClick={onAcceptAll}>
            Accept {counts.suggested} exact {counts.suggested === 1 ? 'match' : 'matches'}
          </button>
        )}
      </div>
      {aiRead && parts.length > 0 && (
        <p className="text-xs text-fd-mute" data-testid="nest-parts-ai-note">
          Read by AI from a PDF with no text layer. These rows import as proposals only — check each against the PDF and
          confirm it on the Unmatched nest parts list after the import.
        </p>
      )}
      {table.warnings.length > 0 && (
        <ul className="space-y-0.5 text-xs text-fd-amber" data-testid="nest-parts-warnings">
          {table.warnings.map(warning => (
            <li key={warning} className="flex items-start gap-1">
              <ExclamationTriangleIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              {warning}
            </li>
          ))}
        </ul>
      )}
      {parts.length === 0 ? (
        <p className="text-xs text-fd-mute">
          {isAiReadTable(table)
            ? 'The AI read found no parts table in this PDF. Its parts need a manual pick later.'
            : table.text_found
              ? 'No parts table was found in this PDF. Its parts can be added from the Unmatched nest parts list later.'
              : 'This PDF has no text layer, so its parts table cannot be read. Its parts need a manual pick later.'}
        </p>
      ) : (
        <table className="w-full table-fixed border-collapse text-xs">
          <caption className="sr-only">Parts cut by {sourceLabel}</caption>
          <colgroup>
            <col style={{ width: '14rem' }} />
            <col style={{ width: '5rem' }} />
            <col style={{ width: '22rem' }} />
            <col style={{ width: '5.5rem' }} />
            <col style={{ width: '5rem' }} />
            <col style={{ width: '9rem' }} />
          </colgroup>
          <thead>
            <tr className="border-b border-fd-line text-left text-[11px] uppercase tracking-wide text-fd-mute">
              <th scope="col" className="px-1 py-1 font-semibold">
                Reference
              </th>
              <th scope="col" className="px-1 py-1 font-semibold">
                Find #
              </th>
              <th scope="col" className="px-1 py-1 font-semibold">
                Part
              </th>
              <th
                scope="col"
                className="px-1 py-1 text-right font-semibold"
                title="Pieces this program makes across all its runs"
              >
                This nest
              </th>
              <th scope="col" className="px-1 py-1 text-right font-semibold" title="The whole job's pieces">
                Job total
              </th>
              <th scope="col" className="px-1 py-1 font-semibold">
                Status
              </th>
            </tr>
          </thead>
          <tbody>
            {parts.map(part => {
              const row = part.row;
              const chip = SOURCE_CHIP[part.source];
              const pickerId = `${pickerIdBase}-${row.row_index}`;
              const options: ComboBoxOption[] = pickerOptions(part, unitLines);
              const flags = row.flags.map(nestPartFlagText).filter((text): text is string => Boolean(text));
              return (
                <tr
                  key={row.row_index}
                  data-testid={`nest-part-row-${row.row_index}`}
                  className="border-b border-fd-line/60 align-top"
                >
                  <td className="truncate px-1 py-1 font-mono text-fd-body" title={row.reference_raw}>
                    {row.reference_raw}
                  </td>
                  <td className="px-1 py-1 font-mono text-fd-ink">{row.find_number ?? '—'}</td>
                  <td className="px-1 py-1">
                    <ComboBox
                      id={pickerId}
                      ariaLabel={`Part for row ${row.label_no} of ${sourceLabel}`}
                      options={options}
                      value={part.part_id != null ? String(part.part_id) : ''}
                      emptyOptionLabel="No part (leave unmatched)"
                      placeholder="Pick the part…"
                      onChange={value => onPick(row.row_index, value ? Number(value) : null)}
                      disabled={aiRead}
                      className="w-full rounded-none border border-fd-line bg-fd-sunken px-2 py-1 text-xs text-fd-ink"
                      noResultsLabel="No BOM line matches"
                    />
                    {(part.source === 'none' || part.source === 'cleared') && row.reason && (
                      <span className="mt-0.5 block text-[11px] text-fd-mute">{nestPartReasonText(row.reason)}</span>
                    )}
                    {flags.length > 0 && (
                      <span className="mt-0.5 block text-[11px] text-fd-amber">{flags.join(' · ')}</span>
                    )}
                  </td>
                  <td className="px-1 py-1 text-right font-mono tabular-nums text-fd-body">
                    {row.sheet_qty}
                    {row.qty_per_run != null && (
                      <span className="block text-[10px] text-fd-mute">{row.qty_per_run}/sheet</span>
                    )}
                    {row.missing_qty > 0 && (
                      <span className="block text-[10px] text-fd-amber">{row.missing_qty} missing</span>
                    )}
                  </td>
                  <td className="px-1 py-1 text-right font-mono tabular-nums text-fd-body">{row.total_qty}</td>
                  <td className="px-1 py-1">
                    <span
                      className={`inline-block rounded-none border px-1 py-0.5 text-[10px] font-semibold uppercase ${chip.className}`}
                    >
                      {chip.label}
                    </span>
                    {(isAiReadTable(table) || row.match_source === 'ai') && <AiReadTag className="ml-1" />}
                    {part.source === 'suggested' && !aiRead && (
                      <button
                        type="button"
                        className="ml-1 inline-flex items-center gap-0.5 text-[11px] font-semibold text-fd-blue hover:underline"
                        onClick={() => onAccept(row.row_index)}
                        aria-label={`Confirm row ${row.label_no} of ${sourceLabel}`}
                      >
                        <CheckIcon className="h-3 w-3" aria-hidden="true" />
                        Confirm
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}

/** The package-level parts strip: unit picker, unit count, accept-all and the quantity check. */
export function NestPartsUnitStrip({
  unitOptions,
  unitPartId,
  onUnitChange,
  unitsText,
  onUnitsChange,
  counts,
  acceptCount,
  onAcceptAll,
  matching,
  matchError,
  quantityWarnings,
  disabled,
}: {
  unitOptions: ComboBoxOption[];
  unitPartId: string;
  onUnitChange: (value: string) => void;
  unitsText: string;
  onUnitsChange: (value: string) => void;
  counts: NestPartsCounts;
  /** Suggestions accept-all may confirm (AI-read rows excluded). Defaults to `counts.suggested`. */
  acceptCount?: number;
  onAcceptAll: () => void;
  matching: boolean;
  matchError: string | null;
  quantityWarnings: string[];
  disabled: boolean;
}) {
  return (
    <div
      data-testid="nest-parts-strip"
      className="flex flex-wrap items-end gap-x-4 gap-y-2 rounded-none border border-fd-line bg-fd-sunken px-3 py-2"
    >
      <span className="pb-1.5 text-[11px] font-semibold uppercase tracking-wide text-fd-mute">Parts</span>
      <div className="min-w-[18rem] flex-1 sm:max-w-[26rem]">
        <label htmlFor="nest-parts-unit" className="block text-xs font-medium text-fd-mute">
          Unit (assembly)
        </label>
        <div className="mt-1">
          <ComboBox
            id="nest-parts-unit"
            ariaLabel="Unit (assembly)"
            options={unitOptions}
            value={unitPartId}
            onChange={onUnitChange}
            emptyOptionLabel="Match each nest by its job"
            placeholder="Match each nest by its job"
            disabled={disabled}
            className="input !py-1 text-sm"
          />
        </div>
      </div>
      <div>
        <label htmlFor="nest-parts-units" className="block text-xs font-medium text-fd-mute">
          Units
        </label>
        <input
          id="nest-parts-units"
          type="number"
          min={1}
          step={1}
          inputMode="numeric"
          value={unitsText}
          onChange={e => onUnitsChange(e.target.value)}
          disabled={disabled}
          aria-describedby="nest-parts-units-help"
          className="input mt-1 w-24 !py-1 text-right text-sm tabular-nums"
        />
      </div>
      {(acceptCount ?? counts.suggested) > 0 && (
        <button type="button" className="btn-primary btn-sm mb-0.5" onClick={onAcceptAll} disabled={disabled}>
          Accept {acceptCount ?? counts.suggested} exact {(acceptCount ?? counts.suggested) === 1 ? 'match' : 'matches'}
        </button>
      )}
      {matching && (
        <span role="status" className="pb-1.5 text-xs text-fd-mute">
          Matching parts…
        </span>
      )}
      <p id="nest-parts-units-help" className="basis-full text-xs text-fd-faint">
        Only an exact, unique find # on the unit&apos;s BOM is proposed; pick the rest by hand. Type the unit count to
        check the job totals against the BOM — blank skips the check. Unconfirmed matches import as proposals and wait
        on the Unmatched nest parts list.
      </p>
      <div className="flex basis-full flex-wrap gap-2 text-xs">
        <span className="rounded-none border border-fd-line bg-fd-panel px-2 py-1 font-semibold text-fd-body">
          {counts.total} {counts.total === 1 ? 'part row' : 'part rows'}
        </span>
        {counts.confirmed > 0 && (
          <span className="rounded-none border border-fd-green/40 bg-fd-green/10 px-2 py-1 font-semibold text-fd-green">
            {counts.confirmed} confirmed
          </span>
        )}
        {counts.suggested > 0 && (
          <span className="rounded-none border border-fd-amber/40 bg-fd-amber/10 px-2 py-1 font-semibold text-fd-amber">
            {counts.suggested} exact {counts.suggested === 1 ? 'match' : 'matches'} to confirm
          </span>
        )}
        {counts.unmatched > 0 && (
          <span className="rounded-none border border-fd-amber/40 bg-fd-amber/10 px-2 py-1 font-semibold text-fd-amber">
            {counts.unmatched} unmatched
          </span>
        )}
        {quantityWarnings.map(warning => (
          <span
            key={warning}
            data-testid="nest-parts-quantity-warning"
            className="rounded-none border border-fd-amber/40 bg-fd-amber/10 px-2 py-1 font-semibold text-fd-amber"
          >
            {warning}
          </span>
        ))}
      </div>
      {matchError && (
        <p role="alert" className="basis-full text-xs text-fd-red">
          {matchError}
        </p>
      )}
    </div>
  );
}
