import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ChevronDownIcon, ChevronRightIcon, DocumentTextIcon } from '@heroicons/react/24/outline';
import { statusColor } from '../../utils/statusColors';
import NestRevisionChip from './NestRevisionChip';
import NestUnitChip from './NestUnitChip';
import {
  nestIsFinished,
  nestIsHeld,
  nestRunsLeft,
  nestSheetLabel,
  sortNestEntries,
  summarizeLaserNests,
  type LaserNestEntry,
} from './laserNestRemaining';

export type NestListFilter = 'open' | 'held' | 'all';

/** URL search params (repo convention: view state that survives reload lives in the URL). */
export const NEST_FILTER_PARAM = 'nests';
export const NEST_GROUP_PARAM = 'nestGroup';

function readFilter(value: string | null): NestListFilter {
  return value === 'held' || value === 'all' ? value : 'open';
}

function nestLabel(entry: LaserNestEntry): string {
  return entry.nest.cnc_number || entry.nest.nest_name;
}

export interface LaserNestCutListProps {
  entries: readonly LaserNestEntry[];
  /** Opens the page's in-app nest PDF viewer. */
  onViewPdf: (nestId: number) => void;
  /** Opens the nest's revision history (the revision chip renders only on a replaced nest). */
  onViewHistory?: (nestId: number) => void;
  /**
   * The page's existing per-nest details and actions (hold, work center, PDF
   * attach / detach, replace, edit, cancel), revealed under the row by "More".
   * The page keeps owning every permission gate and handler.
   */
  renderActions: (entry: LaserNestEntry) => React.ReactNode;
  /** Nest the page's jump search last landed on; the row stays highlighted until the search is cleared. */
  highlightedNestId?: number | null;
  /**
   * Jump-search reveal: each new `revealNonce` un-hides `revealNestId` even when
   * the URL hash is already `#nest-{id}`. Hash handling stays once-per-hash so a
   * poll cannot re-open a fold the user closed.
   */
  revealNestId?: number | null;
  revealNonce?: number;
}

/**
 * The Laser Nest Package card's nest list: one short row per nest, what is left
 * to cut first, finished nests folded into one line. Every row keeps
 * `id="nest-{id}"` so the Operations table's cross-link lands on it; when that
 * hash is targeted the list un-hides the row first.
 */
export function LaserNestCutList({
  entries,
  onViewPdf,
  onViewHistory,
  renderActions,
  highlightedNestId = null,
  revealNestId = null,
  revealNonce = 0,
}: LaserNestCutListProps) {
  const location = useLocation();
  const navigate = useNavigate();
  const searchParams = useMemo(() => new URLSearchParams(location.search), [location.search]);
  const filter = readFilter(searchParams.get(NEST_FILTER_PARAM));
  const bySheet = searchParams.get(NEST_GROUP_PARAM) === 'sheet';
  const [finishedOpen, setFinishedOpen] = useState(false);
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<number>>(() => new Set());

  const summary = useMemo(() => summarizeLaserNests(entries), [entries]);
  const openEntries = useMemo(() => sortNestEntries(entries.filter(e => !nestIsFinished(e))), [entries]);
  const finishedEntries = useMemo(() => sortNestEntries(entries.filter(nestIsFinished)), [entries]);
  const heldEntries = useMemo(() => openEntries.filter(nestIsHeld), [openEntries]);

  // Filter / grouping live in the URL. The hash is carried across (a `#nest-{id}`
  // target must survive a chip click or the On hold -> All fallback below), and
  // the page never jumps to the top.
  const updateParams = useCallback(
    (next: { filter?: NestListFilter; bySheet?: boolean }) => {
      const params = new URLSearchParams(location.search);
      if (next.filter !== undefined) {
        if (next.filter === 'open') params.delete(NEST_FILTER_PARAM);
        else params.set(NEST_FILTER_PARAM, next.filter);
      }
      if (next.bySheet !== undefined) {
        if (next.bySheet) params.set(NEST_GROUP_PARAM, 'sheet');
        else params.delete(NEST_GROUP_PARAM);
      }
      const search = params.toString();
      navigate(
        { pathname: location.pathname, search: search ? `?${search}` : '', hash: location.hash },
        { replace: true, preventScrollReset: true }
      );
    },
    [location.hash, location.pathname, location.search, navigate]
  );

  // A `#nest-{id}` target (the Operations table's cross-link) must never land on a
  // hidden row: unfold the finished group, or fall back to "All", then scroll to it.
  // Each hash is handled ONCE: a re-render (the page's poll, a focus refresh) must
  // not scroll the page back or re-open a fold the user closed. Until the row is
  // actually rendered the effect keeps trying on the next render.
  const hash = location.hash;
  const handledHashRef = useRef<string | null>(null);
  const targetId = useMemo(() => {
    const match = /^#nest-(\d+)$/.exec(hash);
    return match ? Number(match[1]) : null;
  }, [hash]);

  const revealNestRow = useCallback(
    (nestId: number): boolean => {
      const target = entries.find(e => e.nest.id === nestId);
      if (!target) return false;
      if (filter === 'open' && nestIsFinished(target) && !finishedOpen) {
        setFinishedOpen(true);
        return false;
      }
      if (filter === 'held' && !nestIsHeld(target)) {
        updateParams({ filter: 'all' });
        return false;
      }
      const el = document.getElementById(`nest-${nestId}`);
      if (!el) return false;
      if (typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'start' });
      return true;
    },
    [entries, filter, finishedOpen, updateParams]
  );

  useEffect(() => {
    if (targetId === null) {
      handledHashRef.current = null;
      return;
    }
    if (handledHashRef.current === hash) return;
    if (revealNestRow(targetId)) handledHashRef.current = hash;
  }, [hash, revealNestRow, targetId]);

  // Jump search can land on the same nest twice. The hash does not change, so
  // the once-per-hash effect above stays quiet; this nonce is what re-reveals
  // a row the user hid after the first jump.
  const handledRevealRef = useRef(0);
  useEffect(() => {
    if (!revealNonce || revealNestId == null) return;
    if (handledRevealRef.current === revealNonce) return;
    if (revealNestRow(revealNestId)) handledRevealRef.current = revealNonce;
  }, [revealNestId, revealNonce, revealNestRow]);

  const toggleExpanded = (nestId: number) =>
    setExpandedIds(prev => {
      const next = new Set(prev);
      if (next.has(nestId)) next.delete(nestId);
      else next.add(nestId);
      return next;
    });

  const visibleRows: LaserNestEntry[] =
    filter === 'held' ? heldEntries : filter === 'all' ? [...openEntries, ...finishedEntries] : openEntries;
  const showFinishedFold = filter === 'open' && finishedEntries.length > 0;

  const renderRow = (entry: LaserNestEntry) => (
    <NestRow
      key={entry.nest.id}
      entry={entry}
      expanded={expandedIds.has(entry.nest.id)}
      highlighted={highlightedNestId === entry.nest.id}
      onToggle={() => toggleExpanded(entry.nest.id)}
      onViewPdf={onViewPdf}
      onViewHistory={onViewHistory}
      renderActions={renderActions}
    />
  );

  const renderRows = (rows: LaserNestEntry[]) => {
    if (!bySheet) return <ul className="divide-y divide-fd-line">{rows.map(renderRow)}</ul>;
    // Group order: the strip's sheet order (most runs left first), then any sheet
    // whose nests are all finished.
    const order = summary.bySheet.map(group => group.label);
    const groups = new Map<string, LaserNestEntry[]>();
    for (const row of rows) {
      const label = nestSheetLabel(row.nest);
      if (!groups.has(label)) groups.set(label, []);
      groups.get(label)!.push(row);
    }
    const labels = Array.from(groups.keys()).sort((a, b) => {
      const ia = order.indexOf(a);
      const ib = order.indexOf(b);
      return (
        (ia === -1 ? Number.MAX_SAFE_INTEGER : ia) - (ib === -1 ? Number.MAX_SAFE_INTEGER : ib) || a.localeCompare(b)
      );
    });
    return (
      <div className="divide-y divide-fd-line">
        {labels.map(label => {
          const group = groups.get(label)!;
          const left = group.reduce((sum, e) => sum + (nestIsFinished(e) ? 0 : nestRunsLeft(e.nest)), 0);
          return (
            <section key={label} aria-label={`Sheet ${label}`}>
              <h4 className="flex items-baseline gap-2 bg-fd-sunken px-3 py-1.5 text-xs">
                <span className="min-w-0 flex-1 truncate font-semibold text-fd-body">{label}</span>
                <span className="flex-shrink-0 tabular-nums text-fd-mute">
                  {left} {left === 1 ? 'run' : 'runs'} left
                </span>
              </h4>
              <ul className="divide-y divide-fd-line">{group.map(renderRow)}</ul>
            </section>
          );
        })}
      </div>
    );
  };

  const chip = (value: NestListFilter, label: string, count: number) => (
    <button
      type="button"
      onClick={() => updateParams({ filter: value })}
      aria-pressed={filter === value}
      className={`inline-flex min-h-9 items-center gap-1 rounded-sm border px-2.5 text-xs font-medium ${
        filter === value
          ? 'border-fd-blue bg-fd-blue/15 text-fd-ink'
          : 'border-fd-line bg-fd-sunken text-fd-mute hover:text-fd-body'
      }`}
    >
      {label} <span className="tabular-nums">({count})</span>
    </button>
  );

  return (
    <div data-testid="laser-nest-cut-list">
      <div className="mb-2 flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter nests">
        {chip('open', 'Left to cut', summary.nestsOpen)}
        {chip('held', 'On hold', summary.held)}
        {chip('all', 'All', entries.length)}
        <button
          type="button"
          onClick={() => updateParams({ bySheet: !bySheet })}
          aria-pressed={bySheet}
          className={`ml-auto inline-flex min-h-9 items-center rounded-sm border px-2.5 text-xs font-medium ${
            bySheet
              ? 'border-fd-blue bg-fd-blue/15 text-fd-ink'
              : 'border-fd-line bg-fd-sunken text-fd-mute hover:text-fd-body'
          }`}
        >
          By sheet
        </button>
      </div>

      <div className="rounded-sm border border-fd-line bg-fd-sunken/40">
        {visibleRows.length > 0 ? (
          renderRows(visibleRows)
        ) : (
          <p className="px-3 py-4 text-center text-sm text-fd-mute">
            {filter === 'held' ? 'No nests on hold.' : 'Nothing left to cut.'}
          </p>
        )}

        {showFinishedFold && (
          <div className="border-t border-fd-line">
            <button
              type="button"
              onClick={() => setFinishedOpen(open => !open)}
              aria-expanded={finishedOpen}
              className="flex min-h-11 w-full items-center gap-2 px-3 text-left text-xs text-fd-mute hover:text-fd-body"
            >
              {finishedOpen ? (
                <ChevronDownIcon aria-hidden="true" className="h-4 w-4" />
              ) : (
                <ChevronRightIcon aria-hidden="true" className="h-4 w-4" />
              )}
              <span>
                {finishedEntries.length} finished {finishedEntries.length === 1 ? 'nest' : 'nests'} ·{' '}
                {summary.finishedRunsCut} {summary.finishedRunsCut === 1 ? 'run' : 'runs'} cut
              </span>
            </button>
            {finishedOpen && <div className="border-t border-fd-line">{renderRows(finishedEntries)}</div>}
          </div>
        )}
      </div>
    </div>
  );
}

interface NestRowProps {
  entry: LaserNestEntry;
  expanded: boolean;
  highlighted: boolean;
  onToggle: () => void;
  onViewPdf: (nestId: number) => void;
  onViewHistory?: (nestId: number) => void;
  renderActions: (entry: LaserNestEntry) => React.ReactNode;
}

function NestRow({ entry, expanded, highlighted, onToggle, onViewPdf, onViewHistory, renderActions }: NestRowProps) {
  const { nest, operation } = entry;
  const label = nestLabel(entry);
  const planned = Math.max(0, Number(nest.planned_runs) || 0);
  const done = Math.max(0, Number(nest.completed_runs) || 0);
  const finished = nestIsFinished(entry);
  const left = finished ? 0 : nestRunsLeft(nest);
  const pct = planned > 0 ? Math.min(100, Math.round((done / planned) * 100)) : finished ? 100 : 0;
  const spec = nestSheetLabel(nest);
  const panelId = `nest-${nest.id}-actions`;

  return (
    <li
      id={`nest-${nest.id}`}
      className={`scroll-mt-32 ${highlighted ? 'bg-fd-blue/15 ring-2 ring-inset ring-fd-blue' : ''}`}
      data-testid={`nest-row-${nest.id}`}
      data-highlighted={highlighted ? 'true' : undefined}
    >
      {/* Phone: name + (left / PDF / More) on line 1, status / revision chips and the
          sheet spec on line 2, progress on line 3. lg: one dense line. */}
      <div
        className={`grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1 px-3 py-2 lg:grid-cols-[8rem_9rem_16rem_minmax(0,1fr)_auto] lg:gap-x-4 lg:py-1 ${
          finished ? 'opacity-70' : ''
        }`}
      >
        {nest.has_document ? (
          <button
            type="button"
            onClick={() => onViewPdf(nest.id)}
            aria-haspopup="dialog"
            aria-label={`Open nest PDF for CNC# ${label}`}
            title="View nest PDF"
            className="col-span-2 min-w-0 truncate text-left font-mono text-sm font-bold text-fd-blue underline decoration-fd-blue/70 underline-offset-2 hover:text-fd-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-fd-blue lg:col-span-1 lg:col-start-1 lg:row-start-1"
          >
            {label}
          </button>
        ) : (
          <span
            className="col-span-2 min-w-0 truncate font-mono text-sm font-bold text-fd-ink lg:col-span-1 lg:col-start-1 lg:row-start-1"
            title={label}
          >
            {label}
          </span>
        )}

        <div className="col-start-3 row-start-1 flex items-center gap-2 lg:col-start-5">
          <div
            className="w-12 flex-shrink-0 text-right leading-none lg:flex lg:w-20 lg:items-baseline lg:justify-end lg:gap-1"
            data-testid={`nest-left-${nest.id}`}
          >
            <div className={`text-xl font-bold tabular-nums ${left > 0 ? 'text-fd-ink' : 'text-fd-mute'}`}>{left}</div>
            <div className="text-[10px] uppercase tracking-wide text-fd-mute">left</div>
          </div>

          {nest.has_document ? (
            <button
              type="button"
              onClick={() => onViewPdf(nest.id)}
              aria-haspopup="dialog"
              aria-label={`View PDF for CNC# ${label}`}
              className="inline-flex min-h-11 flex-shrink-0 items-center gap-1 rounded-sm border border-fd-line bg-fd-panel px-2 text-xs font-semibold text-fd-blue hover:border-fd-blue focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-fd-blue [@media(pointer:fine)]:min-h-8"
            >
              <DocumentTextIcon aria-hidden="true" className="h-4 w-4" />
              PDF
            </button>
          ) : (
            <span className="inline-flex w-[52px] flex-shrink-0 justify-center text-[10px] text-fd-faint">No PDF</span>
          )}

          <button
            type="button"
            onClick={onToggle}
            aria-expanded={expanded}
            aria-controls={panelId}
            aria-label={`More for CNC# ${label}`}
            className="inline-flex h-11 w-9 flex-shrink-0 items-center justify-center rounded-sm text-fd-mute hover:bg-white/5 hover:text-fd-body focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-fd-blue [@media(pointer:fine)]:h-8"
          >
            <ChevronDownIcon
              aria-hidden="true"
              className={`h-5 w-5 transition-transform ${expanded ? 'rotate-180' : ''}`}
            />
          </button>
        </div>

        <div className="flex items-center gap-1.5 lg:col-start-2 lg:row-start-1">
          <span
            className={`flex-shrink-0 whitespace-nowrap rounded-full px-1.5 py-0.5 text-[10px] font-medium capitalize ${statusColor(operation.status)}`}
          >
            {operation.status.replace('_', ' ')}
          </span>
          <NestRevisionChip
            revision={nest.revision}
            nestLabel={label}
            className="flex-shrink-0"
            onClick={onViewHistory ? () => onViewHistory(nest.id) : undefined}
          />
          <NestUnitChip units={nest.nest_units} />
        </div>

        <div
          className="col-span-2 min-w-0 truncate text-[11px] text-fd-mute lg:col-span-1 lg:col-start-3 lg:row-start-1"
          title={spec}
        >
          {spec}
        </div>

        <div className="col-span-3 flex items-center gap-2 lg:col-span-1 lg:col-start-4 lg:row-start-1">
          {planned > 0 ? (
            <div
              className="h-1 min-w-0 flex-1 overflow-hidden rounded-sm bg-fd-line"
              role="progressbar"
              aria-label={`${label} runs cut`}
              aria-valuemin={0}
              aria-valuemax={planned}
              aria-valuenow={Math.min(done, planned)}
            >
              <div className={`h-full ${finished ? 'bg-emerald-500' : 'bg-fd-blue'}`} style={{ width: `${pct}%` }} />
            </div>
          ) : (
            // No planned runs: nothing to measure, so no progressbar (the text says it).
            <div aria-hidden="true" className="h-1 min-w-0 flex-1 rounded-sm bg-fd-line" />
          )}
          <span className="flex-shrink-0 text-[11px] tabular-nums text-fd-mute">
            {done} of {planned} runs
          </span>
        </div>
      </div>
      {expanded && (
        <div id={panelId} className="border-t border-fd-line bg-fd-sunken px-3 py-2">
          {renderActions(entry)}
        </div>
      )}
    </li>
  );
}

export default LaserNestCutList;
