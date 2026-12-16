import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useLocation, useSearchParams } from 'react-router-dom';
import { ChevronDownIcon, ChevronRightIcon, DocumentTextIcon } from '@heroicons/react/24/outline';
import { statusColor } from '../../utils/statusColors';
import NestRevisionChip from './NestRevisionChip';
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
}

/**
 * The Laser Nest Package card's nest list: one short row per nest, what is left
 * to cut first, finished nests folded into one line. Every row keeps
 * `id="nest-{id}"` so the Operations table's cross-link lands on it; when that
 * hash is targeted the list un-hides the row first.
 */
export function LaserNestCutList({ entries, onViewPdf, onViewHistory, renderActions }: LaserNestCutListProps) {
  const [searchParams, setSearchParams] = useSearchParams();
  const location = useLocation();
  const filter = readFilter(searchParams.get(NEST_FILTER_PARAM));
  const bySheet = searchParams.get(NEST_GROUP_PARAM) === 'sheet';
  const [finishedOpen, setFinishedOpen] = useState(false);
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<number>>(() => new Set());

  const summary = useMemo(() => summarizeLaserNests(entries), [entries]);
  const openEntries = useMemo(() => sortNestEntries(entries.filter(e => !nestIsFinished(e))), [entries]);
  const finishedEntries = useMemo(() => sortNestEntries(entries.filter(nestIsFinished)), [entries]);
  const heldEntries = useMemo(() => openEntries.filter(nestIsHeld), [openEntries]);

  const updateParams = useCallback(
    (next: { filter?: NestListFilter; bySheet?: boolean }) => {
      setSearchParams(
        prev => {
          const params = new URLSearchParams(prev);
          if (next.filter !== undefined) {
            if (next.filter === 'open') params.delete(NEST_FILTER_PARAM);
            else params.set(NEST_FILTER_PARAM, next.filter);
          }
          if (next.bySheet !== undefined) {
            if (next.bySheet) params.set(NEST_GROUP_PARAM, 'sheet');
            else params.delete(NEST_GROUP_PARAM);
          }
          return params;
        },
        { replace: true, preventScrollReset: true }
      );
    },
    [setSearchParams]
  );

  // A `#nest-{id}` target (the Operations table's cross-link) must never land on a
  // hidden row: unfold the finished group, or fall back to "All".
  const [hash, setHash] = useState(() => (typeof window !== 'undefined' ? window.location.hash : ''));
  useEffect(() => {
    setHash(location.hash || window.location.hash);
  }, [location.hash]);
  useEffect(() => {
    const onHashChange = () => setHash(window.location.hash);
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  const targetId = useMemo(() => {
    const match = /^#nest-(\d+)$/.exec(hash);
    return match ? Number(match[1]) : null;
  }, [hash]);

  useEffect(() => {
    if (targetId === null) return;
    const target = entries.find(e => e.nest.id === targetId);
    if (!target) return;
    const finished = nestIsFinished(target);
    if (filter === 'open' && finished) {
      setFinishedOpen(true);
    } else if (filter === 'held' && !nestIsHeld(target)) {
      updateParams({ filter: 'all' });
    }
    // Scroll once the row is rendered (the browser's own jump missed a hidden row).
    const frame = window.requestAnimationFrame(() => {
      const el = document.getElementById(`nest-${targetId}`);
      if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'start' });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [targetId, entries, filter, updateParams]);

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
  onToggle: () => void;
  onViewPdf: (nestId: number) => void;
  onViewHistory?: (nestId: number) => void;
  renderActions: (entry: LaserNestEntry) => React.ReactNode;
}

function NestRow({ entry, expanded, onToggle, onViewPdf, onViewHistory, renderActions }: NestRowProps) {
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
    <li id={`nest-${nest.id}`} className="scroll-mt-20" data-testid={`nest-row-${nest.id}`}>
      <div className={`flex items-center gap-2 px-3 py-2 lg:py-1 ${finished ? 'opacity-70' : ''}`}>
        <div className="min-w-0 flex-1 lg:flex lg:items-center lg:gap-4">
          <div className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 lg:w-56 lg:flex-shrink-0">
            <span className="flex-shrink-0 font-mono text-sm font-bold text-fd-ink">{label}</span>
            <span
              className={`flex-shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-medium capitalize ${statusColor(operation.status)}`}
            >
              {operation.status.replace('_', ' ')}
            </span>
            <NestRevisionChip
              revision={nest.revision}
              nestLabel={label}
              onClick={onViewHistory ? () => onViewHistory(nest.id) : undefined}
            />
          </div>
          <div className="mt-0.5 truncate text-[11px] text-fd-mute lg:mt-0 lg:w-64 lg:flex-shrink-0" title={spec}>
            {spec}
          </div>
          <div className="mt-1 flex items-center gap-2 lg:mt-0 lg:min-w-0 lg:flex-1">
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
            <span className="flex-shrink-0 text-[11px] tabular-nums text-fd-mute">
              {done} of {planned} runs
            </span>
          </div>
        </div>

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
      {expanded && (
        <div id={panelId} className="border-t border-fd-line bg-fd-sunken px-3 py-2">
          {renderActions(entry)}
        </div>
      )}
    </li>
  );
}

export default LaserNestCutList;
