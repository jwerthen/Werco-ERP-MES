/**
 * Laser Nest Parts Backfill — tie existing laser nests to the parts they cut,
 * from the nest PDFs ALREADY STORED in the ERP (PR 6c).
 *
 * What this page does, and what it deliberately does not:
 *
 * 1. **The preview is a pure read.** `POST /laser-nests/parts/backfill/preview`
 *    re-parses the stored PDF of each live nest with no parts rows and returns
 *    the matcher's proposals. Nothing is written. Picking a unit or typing the
 *    unit count re-runs the pure-read `POST /laser-nests/parts/match`.
 * 2. **Only an exact, unique find # is ever proposed.** Everything else comes
 *    back unmatched; the planner may pick one of the BOM lines the server
 *    offers (`candidates`) or leave it. Nothing is matched by part number or
 *    description. A PDF with no text layer is listed as needing manual
 *    linking, with an explicit "Read with AI" (PR 6d): never automatic,
 *    egress-gated server-side (a refusal is shown verbatim), non-optimistic.
 *    The AI only reads the table's text — its rows go through the same
 *    matcher and come back tagged "AI read". They save as PROPOSALS ONLY (the
 *    commit carries the read's `ai_read_token` and no accepted rows; the
 *    server refuses an accepted AI row) and a person confirms each one on the
 *    Unmatched nest parts worklist.
 * 3. **Nothing is saved until the planner accepts and saves.** A `proposed`
 *    row is never a commitment and is never sent. Save posts ONLY the accepted
 *    and picked rows to `POST /laser-nests/parts/backfill/commit`, which the
 *    server gates (409 when the nest gained parts since the preview, 403 for an
 *    API token). Non-optimistic: the save keeps a loading state, a refusal is
 *    shown verbatim, and the list is re-read afterwards.
 * 4. **Quantity check is advisory.** It runs only when the planner types the
 *    unit count (owner decision Q2); blank skips it. Every result is an amber
 *    note, never a block.
 * 5. **Office only.** ADMIN / MANAGER / SUPERVISOR (`work_orders:edit`), like
 *    the nest import and the untied-nest worklist.
 *
 * The page and the job filter live in the URL so they survive a reload.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  CheckCircleIcon,
  DocumentMagnifyingGlassIcon,
  ExclamationTriangleIcon,
  InformationCircleIcon,
} from '@heroicons/react/24/outline';
import api from '../services/api';
import { Button, ConfirmDialog, EmptyState, ErrorState, LoadingButton, useToast } from '../components/ui';
import {
  AiReadTag,
  NestPartsAiReadButton,
  canOfferAiRead,
  isAiReadTable,
  markAiRead,
} from '../components/laser/nestPartsReview';
import { apiErrorDetail } from '../utils/apiError';
import type {
  NestPartCandidate,
  NestPartRowPreview,
  NestPartsBackfillCommitNest,
  NestPartsBackfillCommitUnitNest,
  NestPartsBackfillNest,
  NestPartsBackfillPreviewResponse,
  NestPartsTablePreview,
  NestPartUnit,
} from '../types/laserNestPartsBackfill';

export const BACKFILL_PAGE_SIZE = 25;

/** A planner commitment on one row. `accepted` = the exact match; `picked` = a candidate chosen by hand. */
interface RowDecision {
  part_id: number;
  source: 'accepted' | 'picked';
}
type NestDecisions = Record<number, RowDecision>;

const REASON_LABELS: Record<string, string> = {
  no_find_number: 'No find # in the reference',
  not_on_bom: 'Find # not on the unit BOM',
  ambiguous: 'Find # is on several BOM lines — pick one',
  splice_pieces: 'Splice pieces — pick the piece',
  maybe_truncated: 'Reference may be cut off — check before picking',
  no_unit: 'No unit — pick the unit first',
};

const FLAG_LABELS: Record<string, string> = {
  dash: 'Leading dash dropped',
  maybe_truncated: 'Reference may be cut off',
  not_laser_cut: 'Not laser-cut (hardware / customer-supplied)',
  ambiguous: 'Ambiguous',
};

/** Why a stored PDF gave nothing to commit. A text-less PDF may still be read with AI (PR 6d). */
function unreadableReason(table: NestPartsTablePreview): string {
  if (isAiReadTable(table)) return 'The AI read found no parts table in the PDF. Link its parts by hand.';
  if (!table.text_found) return 'The PDF has no text layer (scanned). Link its parts by hand.';
  if (!table.table_found) return 'No parts table was found in the PDF. Link its parts by hand.';
  return 'The parts table has no rows. Link its parts by hand.';
}

function positiveInt(value: string | null): number | null {
  if (!value || !/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  return parsed > 0 ? parsed : null;
}

function unitLabel(unit: NestPartUnit): string {
  const head = unit.drawing_number || unit.part_number || `Part ${unit.part_id}`;
  return unit.part_name ? `${head} — ${unit.part_name}` : head;
}

function candidateLabel(candidate: NestPartCandidate): string {
  return [candidate.find_number ? `#${candidate.find_number}` : null, candidate.part_number, candidate.part_name]
    .filter(Boolean)
    .join(' — ');
}

/** A nest can be saved once it has a readable table: the text read's, or a signed AI read with rows. */
function canCommitNest(nest: NestPartsBackfillNest, table: NestPartsTablePreview, aiToken?: string | null): boolean {
  return nest.can_commit || (isAiReadTable(table) && table.rows.length > 0 && !!aiToken);
}

function nestTitle(nest: NestPartsBackfillNest): string {
  return nest.cnc_number || nest.nest_name || `Nest ${nest.laser_nest_id}`;
}

/** Keep a decision only while the re-matched row still offers that part. */
function pruneDecisions(decisions: NestDecisions | undefined, rows: NestPartRowPreview[]): NestDecisions {
  const kept: NestDecisions = {};
  if (!decisions) return kept;
  const byIndex = new Map(rows.map(row => [row.row_index, row]));
  Object.entries(decisions).forEach(([key, decision]) => {
    const row = byIndex.get(Number(key));
    if (!row) return;
    const stillOffered =
      (decision.source === 'accepted' && row.status === 'proposed' && row.part_id === decision.part_id) ||
      (decision.source === 'picked' && row.candidates.some(candidate => candidate.part_id === decision.part_id));
    if (stillOffered) kept[Number(key)] = decision;
  });
  return kept;
}

function RowDecisionCell({
  row,
  decision,
  aiRead,
  onChange,
}: {
  row: NestPartRowPreview;
  decision: RowDecision | undefined;
  aiRead: boolean;
  onChange: (decision: RowDecision | null) => void;
}) {
  if (aiRead) {
    // AI rows save as proposals only; a person confirms each on the Unmatched nest parts worklist.
    return (
      <span className="text-xs text-fd-mute">
        {row.status === 'proposed' && row.part_id != null ? 'Saves as a proposal' : 'Saves unmatched'}
      </span>
    );
  }
  if (row.status === 'proposed' && row.part_id != null) {
    const partId = row.part_id;
    return (
      <label className="inline-flex items-center gap-1.5 text-sm text-fd-body">
        <input
          type="checkbox"
          className="checkbox checkbox-xs rounded-none"
          checked={decision?.source === 'accepted'}
          onChange={e => onChange(e.target.checked ? { part_id: partId, source: 'accepted' } : null)}
          aria-label={`Accept row ${row.label_no}`}
        />
        Accept
      </label>
    );
  }
  if (row.candidates.length > 0) {
    return (
      <select
        className="input py-1 text-sm"
        aria-label={`Pick a part for row ${row.label_no}`}
        value={decision?.source === 'picked' ? String(decision.part_id) : ''}
        onChange={e => {
          const value = positiveInt(e.target.value);
          onChange(value == null ? null : { part_id: value, source: 'picked' });
        }}
      >
        <option value="">Leave unmatched</option>
        {row.candidates.map(candidate => (
          <option key={candidate.bom_item_id} value={candidate.part_id}>
            {candidateLabel(candidate)}
            {candidate.not_laser_cut ? ' (not laser-cut)' : ''}
          </option>
        ))}
      </select>
    );
  }
  return <span className="text-xs text-fd-mute">Needs manual linking</span>;
}

function ProposalCell({ row, aiRead }: { row: NestPartRowPreview; aiRead: boolean }) {
  const flags = row.flags.filter(flag => FLAG_LABELS[flag]);
  return (
    <span className="block min-w-0">
      {(aiRead || row.match_source === 'ai') && <AiReadTag className="mb-0.5" />}
      {row.status === 'proposed' && row.part_number ? (
        <>
          <span className="font-mono text-sm text-fd-ink">{row.part_number}</span>
          {row.part_name && <span className="block truncate text-xs text-fd-mute">{row.part_name}</span>}
        </>
      ) : (
        <span className="text-xs text-fd-amber">{REASON_LABELS[row.reason ?? ''] ?? 'Unmatched'}</span>
      )}
      {flags.length > 0 && (
        <span className="mt-0.5 flex flex-wrap gap-1">
          {flags.map(flag => (
            <span
              key={flag}
              className="rounded-sm border border-fd-amber/50 bg-fd-amber/10 px-1 text-[11px] text-fd-amber"
            >
              {FLAG_LABELS[flag]}
            </span>
          ))}
        </span>
      )}
    </span>
  );
}

function NestCard({
  nest,
  table,
  unitOptions,
  decisions,
  unitsText,
  quantityWarnings,
  rematching,
  saving,
  canCommit,
  aiReading,
  aiError,
  onAiRead,
  onDecision,
  onAcceptAll,
  onPickUnit,
  onUnitsText,
  onCheckQuantities,
  onSave,
  onTagAssembly,
}: {
  nest: NestPartsBackfillNest;
  table: NestPartsTablePreview;
  unitOptions: NestPartUnit[];
  decisions: NestDecisions;
  unitsText: string;
  quantityWarnings: string[];
  rematching: boolean;
  saving: boolean;
  canCommit: boolean;
  aiReading: boolean;
  aiError: string | null;
  onAiRead: () => void;
  onDecision: (rowIndex: number, decision: RowDecision | null) => void;
  onAcceptAll: () => void;
  onPickUnit: (unitPartId: number | null) => void;
  onUnitsText: (value: string) => void;
  onCheckQuantities: () => void;
  onSave: () => void;
  onTagAssembly: () => void;
}) {
  const title = nestTitle(nest);
  const headingId = `backfill-nest-${nest.laser_nest_id}`;
  const workOrder = (
    <>
      <Link to={`/work-orders/${nest.work_order_id}`} className="font-mono text-sm text-fd-blue hover:underline">
        {nest.work_order_number ?? `Work order #${nest.work_order_id}`}
      </Link>
      {nest.unit_number && <span className="text-xs text-fd-mute">Unit # {nest.unit_number}</span>}
    </>
  );

  if (!canCommit) {
    return (
      <section
        aria-labelledby={headingId}
        className="rounded-sm border border-fd-line bg-fd-panel p-3"
        data-testid={`backfill-nest-${nest.laser_nest_id}`}
      >
        <div className="flex flex-wrap items-center gap-2">
          <h2 id={headingId} className="font-mono text-sm font-semibold text-fd-ink">
            {title}
          </h2>
          {workOrder}
        </div>
        <p className="mt-1 text-sm text-fd-amber">{unreadableReason(table)}</p>
        {canOfferAiRead(table) && (
          <NestPartsAiReadButton sourceLabel={title} reading={aiReading} error={aiError} onRead={onAiRead} />
        )}
        {table.warnings.length > 0 && (
          <ul className="mt-1 text-xs text-fd-mute">
            {table.warnings.map(warning => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        )}
      </section>
    );
  }

  const aiRead = isAiReadTable(table);
  const decidedCount = Object.keys(decisions).length;
  const proposedCount = table.rows.filter(row => row.status === 'proposed' && row.part_id != null).length;
  const unmatchedCount = table.rows.length - proposedCount;
  const unitPicker = table.unit == null || unitOptions.length > 1;

  return (
    <section
      aria-labelledby={headingId}
      className="rounded-sm border border-fd-line bg-fd-panel"
      data-testid={`backfill-nest-${nest.laser_nest_id}`}
    >
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-fd-line p-3">
        <div className="min-w-0 space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <h2 id={headingId} className="font-mono text-sm font-semibold text-fd-ink">
              {title}
            </h2>
            {workOrder}
            {nest.nest_name && nest.cnc_number && <span className="text-xs text-fd-mute">{nest.nest_name}</span>}
            {isAiReadTable(table) && <AiReadTag />}
            {table.cnc_mismatch && (
              <span className="rounded-sm border border-fd-amber/50 bg-fd-amber/10 px-1 text-[11px] text-fd-amber">
                PDF prints CNC {table.cnc_number ?? '?'}
              </span>
            )}
          </div>
          <p className="text-xs text-fd-mute">
            {table.job ? (
              <>
                Job <span className="font-mono">{table.job}</span>
              </>
            ) : (
              'Job not read'
            )}
            {table.runs != null && ` · ${table.runs} runs`} · {proposedCount} exact match
            {proposedCount === 1 ? '' : 'es'} · {unmatchedCount} unmatched
          </p>
        </div>
        <div className="flex flex-wrap items-end gap-2">
          {unitPicker ? (
            <label className="flex flex-col text-xs text-fd-mute">
              Unit
              <select
                className="input py-1 text-sm"
                value={table.unit?.part_id ?? ''}
                disabled={rematching || unitOptions.length === 0}
                onChange={e => onPickUnit(positiveInt(e.target.value))}
              >
                <option value="">{unitOptions.length === 0 ? 'No unit matches this job' : 'Pick the unit…'}</option>
                {unitOptions.map(unit => (
                  <option key={unit.part_id} value={unit.part_id}>
                    {unitLabel(unit)}
                  </option>
                ))}
              </select>
            </label>
          ) : (
            table.unit && (
              <span className="text-xs text-fd-mute">
                Unit <span className="font-mono text-fd-body">{unitLabel(table.unit)}</span>
              </span>
            )
          )}
          <label className="flex flex-col text-xs text-fd-mute">
            Units in job
            <input
              type="number"
              min={1}
              inputMode="numeric"
              className="input w-24 py-1 text-sm"
              placeholder="blank = skip"
              value={unitsText}
              onChange={e => onUnitsText(e.target.value)}
            />
          </label>
          <LoadingButton size="sm" variant="secondary" loading={rematching} onClick={onCheckQuantities}>
            Check quantities
          </LoadingButton>
          {!aiRead && (
            <Button size="sm" variant="secondary" disabled={proposedCount === 0 || rematching} onClick={onAcceptAll}>
              Accept exact matches
            </Button>
          )}
          {/* With nothing accepted, saving stores every row unmatched (for manual linking). An AI read
              saves its rows as proposals, never confirmed. */}
          <LoadingButton size="sm" loading={saving} disabled={rematching} onClick={onSave}>
            {aiRead
              ? `Save ${table.rows.length} row${table.rows.length === 1 ? '' : 's'} as proposals`
              : decidedCount > 0
                ? `Save ${decidedCount} link${decidedCount === 1 ? '' : 's'}`
                : 'Save, none accepted'}
          </LoadingButton>
          {/* Unit-only tagging re-reads the stored PDF's text table. An AI read of a
              scan has no such table, so the server would 409; keep the action off. */}
          {nest.can_commit && !aiRead && (
            <Button
              size="sm"
              variant="secondary"
              disabled={rematching || saving || table.unit?.part_id == null}
              onClick={onTagAssembly}
              data-testid={`tag-assembly-${nest.laser_nest_id}`}
            >
              Tag assembly only
            </Button>
          )}
        </div>
      </div>

      {(table.warnings.length > 0 || quantityWarnings.length > 0) && (
        <ul
          className="space-y-0.5 border-b border-fd-line bg-fd-amber/10 px-3 py-2 text-xs text-fd-amber"
          role="status"
        >
          {[...table.warnings, ...quantityWarnings].map(warning => (
            <li key={warning} className="flex items-start gap-1.5">
              <ExclamationTriangleIcon className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" aria-hidden="true" />
              {warning}
            </li>
          ))}
        </ul>
      )}

      {aiRead && (
        <p className="border-b border-fd-line px-3 py-2 text-xs text-fd-mute" data-testid="backfill-ai-note">
          Read by AI from a PDF with no text layer. Check each row against the PDF. These rows save as proposals only —
          confirm each one on the Unmatched nest parts list.
        </p>
      )}
      {table.rows.length === 0 ? (
        <p className="p-3 text-sm text-fd-mute">The parts table has no rows.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-fd-line text-left text-[11px] uppercase tracking-wider text-fd-mute">
                <th className="px-3 py-1.5 font-medium">#</th>
                <th className="px-3 py-1.5 font-medium">Reference</th>
                <th className="px-3 py-1.5 font-medium">Find #</th>
                <th className="px-3 py-1.5 text-right font-medium" title="Pieces this program makes / job total">
                  Sheet / Total
                </th>
                <th className="px-3 py-1.5 font-medium">Proposed part</th>
                <th className="px-3 py-1.5 font-medium">Decision</th>
              </tr>
            </thead>
            <tbody>
              {table.rows.map(row => (
                <tr
                  key={row.row_index}
                  className="border-b border-fd-line/60 align-top last:border-b-0"
                  data-testid={`backfill-row-${nest.laser_nest_id}-${row.row_index}`}
                >
                  <td className="px-3 py-1.5 font-mono text-xs tabular-nums text-fd-mute">{row.label_no}</td>
                  <td className="max-w-[18rem] px-3 py-1.5">
                    <span className="block truncate font-mono text-xs text-fd-body" title={row.reference_raw}>
                      {row.reference_raw}
                    </span>
                  </td>
                  <td className="px-3 py-1.5 font-mono text-sm text-fd-ink">{row.find_number ?? '—'}</td>
                  <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums text-fd-body">
                    {row.sheet_qty} / {row.total_qty}
                    {row.missing_qty > 0 && <span className="block text-fd-amber">{row.missing_qty} missing</span>}
                  </td>
                  <td className="px-3 py-1.5">
                    <ProposalCell row={row} aiRead={isAiReadTable(table)} />
                  </td>
                  <td className="px-3 py-1.5">
                    <RowDecisionCell
                      row={row}
                      decision={decisions[row.row_index]}
                      aiRead={aiRead}
                      onChange={decision => onDecision(row.row_index, decision)}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export default function LaserNestPartsBackfill() {
  const { showToast } = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const page = positiveInt(searchParams.get('page')) ?? 1;
  const workOrderId = positiveInt(searchParams.get('work_order_id'));

  const updateParams = useCallback(
    (changes: Record<string, string | null>) => {
      setSearchParams(
        previous => {
          const next = new URLSearchParams(previous);
          Object.entries(changes).forEach(([key, value]) => {
            if (value == null || value === '') next.delete(key);
            else next.set(key, value);
          });
          return next;
        },
        { replace: true }
      );
    },
    [setSearchParams]
  );

  // --- Preview (pure read) ----------------------------------------------------
  const [preview, setPreview] = useState<NestPartsBackfillPreviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const previewRequest = useRef(0);

  // Per-nest client state, keyed by laser_nest_id. Survives a re-read for the
  // nests still listed; pruned for nests that left the list.
  const [overrides, setOverrides] = useState<Record<number, NestPartsTablePreview>>({});
  const [unitOptions, setUnitOptions] = useState<Record<number, NestPartUnit[]>>({});
  const [decisions, setDecisions] = useState<Record<number, NestDecisions>>({});
  const [unitsText, setUnitsText] = useState<Record<number, string>>({});
  const [quantityWarnings, setQuantityWarnings] = useState<Record<number, string[]>>({});
  const [rematching, setRematching] = useState<Record<number, boolean>>({});
  // PR 6d: the explicit AI read per text-less nest (its table lands in `overrides`, tagged `ai`).
  const [aiReading, setAiReading] = useState<Record<number, boolean>>({});
  const [aiErrors, setAiErrors] = useState<Record<number, string>>({});
  // Which stored PDF each AI read read: a re-read listing a different PDF drops that AI table.
  const aiDocument = useRef<Record<number, number>>({});
  // The signed AI read per nest, sent back on its save (the rows land as proposals).
  const [aiTokens, setAiTokens] = useState<Record<number, string | null>>({});

  const loadPreview = useCallback(async () => {
    const requestId = ++previewRequest.current;
    setLoading(true);
    setError(null);
    try {
      const value = await api.previewLaserNestPartsBackfill({
        limit: BACKFILL_PAGE_SIZE,
        offset: (page - 1) * BACKFILL_PAGE_SIZE,
        work_order_id: workOrderId ?? undefined,
      });
      if (requestId !== previewRequest.current) return;
      setPreview(value);
      const listed = new Set(value.nests.map(nest => nest.laser_nest_id));
      const prune = <T,>(state: Record<number, T>): Record<number, T> =>
        Object.fromEntries(Object.entries(state).filter(([id]) => listed.has(Number(id)))) as Record<number, T>;
      const documentOf = new Map(value.nests.map(nest => [nest.laser_nest_id, nest.document_id]));
      const staleAi = new Set(
        Object.entries(aiDocument.current)
          .filter(([id, documentId]) => documentOf.get(Number(id)) !== documentId)
          .map(([id]) => Number(id))
      );
      staleAi.forEach(id => delete aiDocument.current[id]);
      setOverrides(previous => {
        const kept = prune(previous);
        // An AI table read from a PDF the nest no longer carries is not a reading of this nest.
        Object.keys(kept).forEach(id => {
          if (isAiReadTable(kept[Number(id)]) && staleAi.has(Number(id))) delete kept[Number(id)];
        });
        return kept;
      });
      setAiErrors(prune);
      setAiTokens(previous => {
        const kept = prune(previous);
        staleAi.forEach(id => delete kept[id]);
        return kept;
      });
      setDecisions(prune);
      setUnitsText(prune);
      setQuantityWarnings(prune);
      setUnitOptions(previous => {
        const next = prune(previous);
        value.nests.forEach(nest => {
          if (!next[nest.laser_nest_id]) {
            next[nest.laser_nest_id] = nest.parts_table.unit_candidates ?? [];
          }
        });
        return next;
      });
    } catch (err) {
      if (requestId !== previewRequest.current) return;
      setError(apiErrorDetail(err, "Couldn't read the stored nest PDFs."));
    } finally {
      if (requestId === previewRequest.current) setLoading(false);
    }
  }, [page, workOrderId]);

  useEffect(() => {
    void loadPreview();
  }, [loadPreview]);

  const nests = useMemo(() => preview?.nests ?? [], [preview]);
  const tableFor = useCallback(
    (nest: NestPartsBackfillNest): NestPartsTablePreview => overrides[nest.laser_nest_id] ?? nest.parts_table,
    [overrides]
  );

  // --- Re-match (pure read) ---------------------------------------------------
  const rematch = useCallback(
    async (nest: NestPartsBackfillNest, unitPartId: number | null, unitsRaw: string) => {
      const table = tableFor(nest);
      const id = nest.laser_nest_id;
      const units = positiveInt(unitsRaw.trim());
      setRematching(previous => ({ ...previous, [id]: true }));
      try {
        const result = await api.matchBackfillNestParts({
          unit_part_id: unitPartId,
          units,
          nests: [
            {
              key: String(id),
              job: table.job,
              runs: table.runs,
              rows: table.rows.map(row => ({
                row_index: row.row_index,
                reference_raw: row.reference_raw,
                sheet_qty: row.sheet_qty,
                total_qty: row.total_qty,
                missing_qty: row.missing_qty,
              })),
            },
          ],
        });
        const matched = result.nests.find(entry => entry.key === String(id));
        if (!matched) return;
        // The match endpoint re-derives find #s and proposals; the PDF's own
        // columns (label, quantities, raw reference) stay as the preview read them.
        const byIndex = new Map(matched.rows.map(row => [row.row_index, row]));
        const rows = table.rows.map(row => {
          const fresh = byIndex.get(row.row_index);
          return fresh
            ? {
                ...row,
                find_number: fresh.find_number,
                flags: fresh.flags,
                status: fresh.status,
                part_id: fresh.part_id,
                bom_item_id: fresh.bom_item_id,
                part_number: fresh.part_number,
                part_name: fresh.part_name,
                reason: fresh.reason,
                candidates: fresh.candidates,
              }
            : row;
        });
        setOverrides(previous => ({
          ...previous,
          [id]: { ...table, unit: matched.unit, rows, warnings: matched.warnings },
        }));
        setUnitOptions(previous => {
          const known = previous[id] ?? [];
          const extra = matched.unit_candidates.filter(unit => !known.some(k => k.part_id === unit.part_id));
          return extra.length ? { ...previous, [id]: [...known, ...extra] } : previous;
        });
        setDecisions(previous => ({ ...previous, [id]: pruneDecisions(previous[id], rows) }));
        setQuantityWarnings(previous => ({ ...previous, [id]: result.quantity_warnings ?? [] }));
      } catch (err) {
        showToast('error', apiErrorDetail(err, "Couldn't re-check this nest's parts."));
      } finally {
        setRematching(previous => ({ ...previous, [id]: false }));
      }
    },
    [tableFor, showToast]
  );

  // --- Decisions --------------------------------------------------------------
  const setDecision = (nestId: number, rowIndex: number, decision: RowDecision | null) => {
    setDecisions(previous => {
      const current = { ...(previous[nestId] ?? {}) };
      if (decision) current[rowIndex] = decision;
      else delete current[rowIndex];
      return { ...previous, [nestId]: current };
    });
  };

  const acceptExact = (nest: NestPartsBackfillNest) => {
    const table = tableFor(nest);
    if (!canCommitNest(nest, table, aiTokens[nest.laser_nest_id]) || isAiReadTable(table)) return;
    setDecisions(previous => {
      const current = { ...(previous[nest.laser_nest_id] ?? {}) };
      table.rows.forEach(row => {
        if (row.status === 'proposed' && row.part_id != null && !current[row.row_index]) {
          current[row.row_index] = { part_id: row.part_id, source: 'accepted' };
        }
      });
      return { ...previous, [nest.laser_nest_id]: current };
    });
  };

  const acceptAllExact = () => nests.forEach(nest => acceptExact(nest));

  const exactOnPage = nests.reduce((sum, nest) => {
    if (!canCommitNest(nest, tableFor(nest), aiTokens[nest.laser_nest_id]) || isAiReadTable(tableFor(nest))) {
      return sum;
    }
    return sum + tableFor(nest).rows.filter(row => row.status === 'proposed' && row.part_id != null).length;
  }, 0);
  const decidedNests = nests.filter(nest => Object.keys(decisions[nest.laser_nest_id] ?? {}).length > 0);
  const decidedRows = decidedNests.reduce(
    (sum, nest) => sum + Object.keys(decisions[nest.laser_nest_id] ?? {}).length,
    0
  );
  const unreadable = nests.filter(nest => !canCommitNest(nest, tableFor(nest), aiTokens[nest.laser_nest_id])).length;

  // --- AI read (PR 6d): explicit, server-gated, non-optimistic ---------------
  const readWithAi = async (nest: NestPartsBackfillNest) => {
    const id = nest.laser_nest_id;
    const current = tableFor(nest);
    if (!canOfferAiRead(current) || aiReading[id]) return;
    setAiReading(previous => ({ ...previous, [id]: true }));
    setAiErrors(previous => {
      const next = { ...previous };
      delete next[id];
      return next;
    });
    try {
      const result = await api.aiReadBackfillNestParts(id, {
        unit_part_id: current.unit?.part_id ?? null,
        units: positiveInt((unitsText[id] ?? '').trim()),
      });
      const table = markAiRead(result.parts_table);
      aiDocument.current[id] = nest.document_id;
      setAiTokens(previous => ({ ...previous, [id]: result.ai_read_token ?? null }));
      setOverrides(previous => ({ ...previous, [id]: table }));
      setDecisions(previous => ({ ...previous, [id]: {} }));
      setQuantityWarnings(previous => ({ ...previous, [id]: result.quantity_warnings ?? [] }));
      setUnitOptions(previous => {
        const known = previous[id] ?? [];
        const extra = (table.unit_candidates ?? []).filter(unit => !known.some(k => k.part_id === unit.part_id));
        return extra.length ? { ...previous, [id]: [...known, ...extra] } : previous;
      });
    } catch (err) {
      // AI reading off for the company, a PDF that changed, an API token, ... — the server's words.
      setAiErrors(previous => ({ ...previous, [id]: apiErrorDetail(err, "Couldn't read this PDF with AI.") }));
    } finally {
      setAiReading(previous => ({ ...previous, [id]: false }));
    }
  };

  // --- Commit (server-gated, non-optimistic) ----------------------------------
  const [commitTarget, setCommitTarget] = useState<number[] | null>(null);
  const [unitCommitTarget, setUnitCommitTarget] = useState<number[] | null>(null);
  const [committing, setCommitting] = useState(false);

  const commitPayload = (ids: number[]): NestPartsBackfillCommitNest[] =>
    nests
      .filter(
        nest => canCommitNest(nest, tableFor(nest), aiTokens[nest.laser_nest_id]) && ids.includes(nest.laser_nest_id)
      )
      .map(nest => {
        const nestDecisions = decisions[nest.laser_nest_id] ?? {};
        const table = tableFor(nest);
        return {
          laser_nest_id: nest.laser_nest_id,
          document_id: nest.document_id,
          unit_part_id: tableFor(nest).unit?.part_id ?? null,
          units: positiveInt((unitsText[nest.laser_nest_id] ?? '').trim()),
          // Only the planner's commitments; a `proposed` row is never sent. An AI read sends none:
          // its signed rows are stored as proposals (the server refuses an accepted AI row).
          accepted: isAiReadTable(table)
            ? []
            : Object.entries(nestDecisions)
                .map(([rowIndex, decision]) => ({ row_index: Number(rowIndex), part_id: decision.part_id }))
                .sort((a, b) => a.row_index - b.row_index),
          ...(isAiReadTable(table) && aiTokens[nest.laser_nest_id]
            ? { ai_read_token: aiTokens[nest.laser_nest_id] as string }
            : {}),
        };
      });

  const pendingAiRows = commitTarget
    ? commitTarget.reduce((sum, id) => {
        const nest = nests.find(candidate => candidate.laser_nest_id === id);
        const table = nest ? tableFor(nest) : null;
        return table && isAiReadTable(table) ? sum + table.rows.length : sum;
      }, 0)
    : 0;

  const pendingRows = commitTarget
    ? commitTarget.reduce((sum, id) => sum + Object.keys(decisions[id] ?? {}).length, 0)
    : 0;

  const unitCommitPayload = (ids: number[]): NestPartsBackfillCommitUnitNest[] =>
    nests
      .filter(
        nest =>
          nest.can_commit &&
          !isAiReadTable(tableFor(nest)) &&
          ids.includes(nest.laser_nest_id) &&
          tableFor(nest).unit?.part_id != null
      )
      .map(nest => ({
        laser_nest_id: nest.laser_nest_id,
        document_id: nest.document_id,
        unit_part_id: tableFor(nest).unit!.part_id,
        units: positiveInt((unitsText[nest.laser_nest_id] ?? '').trim()),
      }));

  const handleUnitCommit = async () => {
    if (!unitCommitTarget) return;
    const payload = unitCommitPayload(unitCommitTarget);
    if (payload.length === 0) {
      setUnitCommitTarget(null);
      return;
    }
    setCommitting(true);
    try {
      const result = await api.commitLaserNestPartsBackfillUnit({ nests: payload });
      const saved = result?.nests ?? [];
      const nestCount = saved.length || payload.length;
      showToast(
        'success',
        `Tagged the assembly on ${nestCount} nest${nestCount === 1 ? '' : 's'}. Cut parts were left unmatched.`
      );
      setUnitCommitTarget(null);
      void loadPreview();
    } catch (err) {
      showToast('error', apiErrorDetail(err, "Couldn't tag the assembly."));
      setUnitCommitTarget(null);
      void loadPreview();
    } finally {
      setCommitting(false);
    }
  };

  const handleCommit = async () => {
    if (!commitTarget) return;
    const payload = commitPayload(commitTarget);
    if (payload.length === 0) {
      setCommitTarget(null);
      return;
    }
    setCommitting(true);
    try {
      const result = await api.commitLaserNestPartsBackfill({ nests: payload });
      const saved = result?.nests ?? [];
      const confirmed = saved.reduce((sum, nest) => sum + (nest.confirmed ?? 0), 0);
      const unmatched = saved.reduce((sum, nest) => sum + (nest.unmatched ?? 0), 0);
      const nestCount = saved.length || payload.length;
      showToast(
        'success',
        `Saved ${confirmed} part link${confirmed === 1 ? '' : 's'} on ${nestCount} nest${nestCount === 1 ? '' : 's'}` +
          (unmatched > 0 ? `; ${unmatched} row${unmatched === 1 ? '' : 's'} left unmatched for manual linking.` : '.')
      );
      const committedIds = new Set(payload.map(nest => nest.laser_nest_id));
      setDecisions(previous =>
        Object.fromEntries(Object.entries(previous).filter(([id]) => !committedIds.has(Number(id))))
      );
      setCommitTarget(null);
      void loadPreview();
    } catch (err) {
      // A refusal (409: the nest gained parts or a new PDF since this preview,
      // or its PDF has no table; 403; 503 audit unavailable) is shown
      // verbatim and the list is re-read so it reflects what the server holds.
      showToast('error', apiErrorDetail(err, "Couldn't save the part links."));
      setCommitTarget(null);
      void loadPreview();
    } finally {
      setCommitting(false);
    }
  };

  const total = preview?.total ?? 0;
  const hasNext = preview ? preview.offset + preview.nests.length < preview.total : false;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-start gap-3">
          <DocumentMagnifyingGlassIcon className="h-7 w-7 flex-shrink-0 text-fd-blue" aria-hidden="true" />
          <div>
            <h1 className="text-2xl font-bold text-fd-ink">Laser Nest Parts Backfill</h1>
            <p className="max-w-3xl text-sm text-fd-mute">
              Laser nests imported before part links existed. Each nest&apos;s stored PDF is re-read and its parts table
              matched to the unit&apos;s BOM by find number. Nothing is saved until you accept rows and save, or tag
              the assembly only.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="secondary" disabled={exactOnPage === 0 || loading} onClick={acceptAllExact}>
            <CheckCircleIcon className="mr-1 h-4 w-4" aria-hidden="true" />
            Accept all exact matches
          </Button>
          <LoadingButton
            loading={committing}
            disabled={decidedRows === 0}
            onClick={() => setCommitTarget(decidedNests.map(nest => nest.laser_nest_id))}
          >
            Save accepted links{decidedRows > 0 ? ` (${decidedRows})` : ''}
          </LoadingButton>
        </div>
      </div>

      <div className="rounded-sm border border-fd-line bg-fd-panel p-3">
        <div className="flex items-start gap-2.5">
          <InformationCircleIcon className="mt-0.5 h-5 w-5 flex-shrink-0 text-fd-blue" aria-hidden="true" />
          <div className="space-y-1 text-sm text-fd-body">
            <p>
              Only an exact, unique find number on the unit&apos;s BOM is proposed. Splice pieces, repeated find numbers
              and references that may be cut off are left for you to pick; nothing is matched by part number or
              description. A scanned PDF with no text is listed for manual linking; you may ask AI to read its table
              (Read with AI) — its rows are matched the same way, tagged AI read, and saved as proposals that a person
              confirms on the Unmatched nest parts list.
            </p>
            <p className="text-xs text-fd-mute">
              Type the unit count to check quantities against the BOM (advisory only — blank skips the check). Saving a
              nest confirms each accepted link in your name, stores every other row of its table unmatched for manual
              linking, and takes the nest off this list, so decide every row you can first. A nest that gained parts or
              a new PDF since this page was read is refused, and nothing in that save is written. Only nests whose PDF
              you may open are listed.
            </p>
          </div>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3 text-sm text-fd-mute">
        <span data-testid="backfill-total">
          {loading && !preview ? '—' : total.toLocaleString()} nest{total === 1 ? '' : 's'} without parts
        </span>
        {unreadable > 0 && <span className="text-fd-amber">{unreadable} on this page need manual linking</span>}
        {workOrderId != null && (
          <span className="inline-flex items-center gap-2 rounded-sm border border-fd-blue/50 bg-fd-blue/10 px-2 py-0.5 text-fd-body">
            Work order #{workOrderId}
            <button
              type="button"
              className="text-xs text-fd-blue hover:underline"
              onClick={() => updateParams({ work_order_id: null, page: null })}
            >
              Show every job
            </button>
          </span>
        )}
      </div>

      {!error && (preview?.quantity_warnings?.length ?? 0) > 0 && (
        <ul
          className="space-y-0.5 rounded-sm border border-fd-amber/50 bg-fd-amber/10 p-3 text-xs text-fd-amber"
          role="status"
          data-testid="backfill-quantity-warnings"
        >
          {preview?.quantity_warnings.map(warning => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      )}

      {error ? (
        <ErrorState title="Couldn't read the stored nest PDFs" message={error} onRetry={() => void loadPreview()} />
      ) : loading && !preview ? (
        <p className="text-sm text-fd-mute">Reading stored nest PDFs…</p>
      ) : nests.length === 0 ? (
        <EmptyState
          icon={CheckCircleIcon}
          title={page > 1 ? 'Nothing on this page' : 'Every nest with a stored PDF has parts'}
          description={
            page > 1
              ? 'Fewer nests are left than this page — some were linked since.'
              : 'No live laser nest with a stored PDF is missing its parts table.'
          }
          action={page > 1 ? { label: 'Back to page 1', onClick: () => updateParams({ page: null }) } : undefined}
        />
      ) : (
        <div className="space-y-3">
          {nests.map(nest => {
            const id = nest.laser_nest_id;
            return (
              <NestCard
                key={id}
                nest={nest}
                table={tableFor(nest)}
                unitOptions={unitOptions[id] ?? nest.parts_table.unit_candidates ?? []}
                decisions={decisions[id] ?? {}}
                unitsText={unitsText[id] ?? ''}
                quantityWarnings={quantityWarnings[id] ?? []}
                rematching={!!rematching[id]}
                saving={committing && !!commitTarget?.includes(id)}
                canCommit={canCommitNest(nest, tableFor(nest), aiTokens[nest.laser_nest_id])}
                aiReading={!!aiReading[id]}
                aiError={aiErrors[id] ?? null}
                onAiRead={() => void readWithAi(nest)}
                onDecision={(rowIndex, decision) => setDecision(id, rowIndex, decision)}
                onAcceptAll={() => acceptExact(nest)}
                onPickUnit={unitPartId => void rematch(nest, unitPartId, unitsText[id] ?? '')}
                onUnitsText={value => setUnitsText(previous => ({ ...previous, [id]: value }))}
                onCheckQuantities={() => void rematch(nest, tableFor(nest).unit?.part_id ?? null, unitsText[id] ?? '')}
                onSave={() => setCommitTarget([id])}
                onTagAssembly={() => setUnitCommitTarget([id])}
              />
            );
          })}
        </div>
      )}

      {(page > 1 || hasNext) && (
        <div className="flex items-center justify-between">
          <Button
            variant="secondary"
            size="sm"
            disabled={page <= 1 || loading}
            onClick={() => updateParams({ page: page > 2 ? String(page - 1) : null })}
          >
            Previous
          </Button>
          <span className="text-xs text-fd-mute">
            Page {page} · {BACKFILL_PAGE_SIZE} per page
          </span>
          <Button
            variant="secondary"
            size="sm"
            disabled={!hasNext || loading}
            onClick={() => updateParams({ page: String(page + 1) })}
          >
            Next
          </Button>
        </div>
      )}

      <ConfirmDialog
        open={commitTarget != null}
        title="Save part links"
        message={
          pendingAiRows > 0
            ? `Save ${pendingAiRows} row${pendingAiRows === 1 ? '' : 's'} read by AI as proposals? Nothing is confirmed: each proposal waits on the Unmatched nest parts list for a person to check it against the PDF and confirm it. The save is audited as an AI read, and the nest leaves this list.`
            : `Save ${pendingRows} accepted part link${pendingRows === 1 ? '' : 's'} on ${
                commitTarget?.length ?? 0
              } nest${commitTarget?.length === 1 ? '' : 's'}? Accepted links are confirmed in your name and audited as a backfill. Every other row of each saved nest's parts table is stored unmatched, for manual linking, and a saved nest leaves this list.`
        }
        confirmLabel="Save links"
        variant="info"
        pending={committing}
        onConfirm={() => void handleCommit()}
        onCancel={() => setCommitTarget(null)}
      />

      <ConfirmDialog
        open={unitCommitTarget != null}
        title="Tag assembly only"
        message={`Tag the assembly on ${unitCommitTarget?.length ?? 0} nest${
          unitCommitTarget?.length === 1 ? '' : 's'
        } without confirming cut parts? Every row of each nest's parts table is stored unmatched with that assembly, the save is audited, and a tagged nest leaves this list.`}
        confirmLabel="Tag assembly"
        variant="info"
        pending={committing}
        onConfirm={() => void handleUnitCommit()}
        onCancel={() => setUnitCommitTarget(null)}
      />
    </div>
  );
}
