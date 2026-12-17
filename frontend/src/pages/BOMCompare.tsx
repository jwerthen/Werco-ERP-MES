/**
 * BOM revision compare — `/parts/:id/bom-compare?from=<bomId>&to=<bomId>` (Unit Change Log PR 7c).
 *
 * Two BOMs of one part, side by side. The server (`GET /bom/compare`) pairs the lines — on the
 * normalized find #, then the item number when the find # is blank, then key + component when a
 * key repeats — and returns lines it cannot tell apart UNPAIRED in `unmatched`; this page renders
 * exactly what it returns and never re-diffs. Which revisions
 * are compared and whether unchanged lines show are URL state (`from`, `to`, `all=1`), so a
 * reload, a shared link or a print keeps the view.
 *
 * Pure read. Exports go through the audited `/exports/bom/export` (Admin / Manager).
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { ArrowDownTrayIcon, ArrowsRightLeftIcon, PrinterIcon } from '@heroicons/react/24/outline';
import api from '../services/api';
import type { Part } from '../types';
import type { BOM } from '../types/engineering';
import { BOM_SOURCING_LABELS, type BOMSourcing } from '../types/engineering';
import type { BOMCompareLine, BOMCompareResult, BOMCompareRowStatus } from '../types/bomCompare';
import { Breadcrumbs, Button, EmptyState, ErrorState, LoadingButton, StatusBadge, useToast } from '../components/ui';
import { PageHeader } from '../components/ui/PageHeader';
import { SkeletonTable } from '../components/ui/Skeleton';
import { bomRevisionLabel, defaultCompareFrom } from '../components/parts/BOMRevisionBar';
import { useAuth } from '../context/AuthContext';
import { canExportRecords } from '../utils/recordWriteAccess';
import { toDisplayString } from '../utils/apiError';
import { saveImportDownload } from '../components/imports/RecoverableImport';

const ROW_STATUS_COLORS: Record<BOMCompareRowStatus, string> = {
  added: 'bg-fd-raised text-fd-body',
  removed: 'bg-fd-red/15 text-fd-red',
  changed: 'bg-fd-amber/15 text-fd-amber',
  unchanged: 'bg-fd-raised text-fd-mute',
};

const ROW_TINT: Record<BOMCompareRowStatus, string> = {
  added: '',
  removed: 'bg-fd-red/5',
  changed: 'bg-fd-amber/5',
  unchanged: '',
};

function summaryChipClass(status: BOMCompareRowStatus, count: number): string {
  if (count === 0 && (status === 'removed' || status === 'changed')) return 'bg-fd-green/15 text-fd-green';
  return ROW_STATUS_COLORS[status];
}

/** The line columns each side shows, and the compare field names that light each one up. */
const SIDE_COLUMNS: { label: string; fields: string[]; render: (line: BOMCompareLine) => React.ReactNode }[] = [
  // Find # / item # are the pairing key, never a changed field, so they are never highlighted.
  { label: 'Find #', fields: [], render: line => line.find_number || '—' },
  { label: 'Item', fields: [], render: line => line.item_number ?? '—' },
  {
    label: 'Component',
    fields: ['component'],
    render: line => componentLabel(line),
  },
  {
    label: 'Qty',
    fields: ['quantity', 'unit_of_measure'],
    render: line => (
      <span className="tabular-nums">
        {line.quantity}
        {line.unit_of_measure ? ` ${line.unit_of_measure}` : ''}
      </span>
    ),
  },
  {
    label: 'Sourcing',
    fields: ['sourcing'],
    render: line => (line.sourcing ? (BOM_SOURCING_LABELS[line.sourcing as BOMSourcing] ?? line.sourcing) : '—'),
  },
  { label: 'Splice', fields: ['splice_group'], render: line => line.splice_group || '—' },
  {
    label: 'Other',
    fields: ['item_type', 'line_type', 'is_optional', 'reference_designator'],
    render: line =>
      [line.item_type, line.line_type, line.is_optional ? 'optional' : null, line.reference_designator]
        .filter(Boolean)
        .join(' · ') || '—',
  },
];

export function componentLabel(
  line: Pick<BOMCompareLine, 'component_part_id' | 'component_part_number' | 'component_revision'>
): string {
  const number = line.component_part_number;
  if (!number) return `Part #${line.component_part_id}`;
  return line.component_revision ? `${number} rev ${line.component_revision}` : number;
}

function SideCells({
  line,
  changed,
  side,
}: {
  line: BOMCompareLine | null;
  changed: Set<string>;
  side: 'left' | 'right';
}) {
  if (!line) {
    return (
      <td
        colSpan={SIDE_COLUMNS.length}
        className={`px-2 py-1.5 text-xs italic text-fd-mute ${side === 'left' ? 'border-r border-fd-line' : ''}`}
      >
        Not on this revision
      </td>
    );
  }
  return (
    <>
      {SIDE_COLUMNS.map((col, index) => {
        const hit = col.fields.some(f => changed.has(f));
        const last = index === SIDE_COLUMNS.length - 1;
        return (
          <td
            key={col.label}
            className={`whitespace-nowrap px-2 py-1.5 text-xs ${hit ? 'font-semibold text-fd-amber' : 'text-fd-body'} ${
              last && side === 'left' ? 'border-r border-fd-line' : ''
            }`}
            data-changed={hit ? 'true' : undefined}
          >
            {col.render(line)}
          </td>
        );
      })}
    </>
  );
}

function UnmatchedList({ title, lines }: { title: string; lines: BOMCompareLine[] }) {
  return (
    <div className="border border-fd-line">
      <div className="border-b border-fd-line px-3 py-1.5 text-[11px] uppercase tracking-wide text-fd-mute">
        {title} ({lines.length})
      </div>
      {lines.length === 0 ? (
        <p className="px-3 py-2 text-xs text-slate-500">None.</p>
      ) : (
        <ul className="divide-y divide-slate-800">
          {lines.map(line => (
            <li key={line.bom_item_id} className="px-3 py-1.5 text-xs text-slate-200 flex gap-3">
              <span className="w-16 text-slate-400">Find {line.find_number || '—'}</span>
              <span className="w-14 text-slate-400">Item {line.item_number ?? '—'}</span>
              <span className="flex-1">{componentLabel(line)}</span>
              <span className="tabular-nums">
                {line.quantity}
                {line.unit_of_measure ? ` ${line.unit_of_measure}` : ''}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function BOMCompare() {
  const { id } = useParams<{ id: string }>();
  const partId = Number(id);
  const [searchParams, setSearchParams] = useSearchParams();
  const { user } = useAuth();
  const { showToast } = useToast();
  const canExport = canExportRecords(user);

  const [part, setPart] = useState<Part | null>(null);
  const [boms, setBoms] = useState<BOM[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [result, setResult] = useState<BOMCompareResult | null>(null);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [comparing, setComparing] = useState(false);
  const [compareAttempt, setCompareAttempt] = useState(0);
  const [exportingId, setExportingId] = useState<number | null>(null);

  const showAll = searchParams.get('all') === '1';
  const requestedFrom = Number(searchParams.get('from') || 0) || null;
  const requestedTo = Number(searchParams.get('to') || 0) || null;

  useEffect(() => {
    let cancelled = false;
    setLoadError(false);
    Promise.all([api.getPart(partId), api.getBOMsForPart(partId)])
      .then(([partData, bomRows]) => {
        if (cancelled) return;
        setPart(partData);
        setBoms([...bomRows].sort((a, b) => a.id - b.id));
      })
      .catch(() => {
        if (!cancelled) setLoadError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [partId, loadAttempt]);

  // Resolve the two sides: the URL's ids when they name this part's BOMs; otherwise TO defaults to
  // the active BOM (else the newest) and FROM to the revision before it.
  const { fromBom, toBom } = useMemo(() => {
    if (!boms || boms.length === 0) return { fromBom: null, toBom: null };
    const byId = (bomId: number | null) => (bomId ? (boms.find(b => b.id === bomId) ?? null) : null);
    const to = byId(requestedTo) ?? boms.find(b => b.is_active) ?? boms[boms.length - 1];
    const from = byId(requestedFrom) ?? defaultCompareFrom(boms, to);
    return { fromBom: from, toBom: to };
  }, [boms, requestedFrom, requestedTo]);

  const sameSide = !!fromBom && !!toBom && fromBom.id === toBom.id;

  useEffect(() => {
    if (!fromBom || !toBom || sameSide) {
      setResult(null);
      return;
    }
    let cancelled = false;
    setComparing(true);
    setCompareError(null);
    api
      .compareBOMs(fromBom.id, toBom.id)
      .then(data => {
        if (!cancelled) setResult(data);
      })
      .catch((err: any) => {
        if (cancelled) return;
        setResult(null);
        setCompareError(toDisplayString(err?.response?.data?.detail) || 'The revisions could not be compared.');
      })
      .finally(() => {
        if (!cancelled) setComparing(false);
      });
    return () => {
      cancelled = true;
    };
  }, [fromBom, toBom, sameSide, compareAttempt]);

  const setParam = useCallback(
    (updates: Record<string, string | null>) => {
      const next = new URLSearchParams(searchParams);
      for (const [key, value] of Object.entries(updates)) {
        if (value) next.set(key, value);
        else next.delete(key);
      }
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams]
  );

  const exportBom = async (bom: BOM) => {
    if (exportingId) return;
    setExportingId(bom.id);
    try {
      const { blob, filename } = await api.exportBOM(bom.id, 'xlsx');
      saveImportDownload(blob, filename);
    } catch (err: any) {
      showToast('error', toDisplayString(err?.response?.data?.detail) || 'The BOM could not be exported.');
    } finally {
      setExportingId(null);
    }
  };

  const rows = useMemo(() => result?.rows ?? [], [result]);
  const visibleRows = showAll ? rows : rows.filter(row => row.status !== 'unchanged');
  const unmatched = result?.unmatched ?? [];
  const unmatchedCount = (result?.summary.unmatched_from ?? 0) + (result?.summary.unmatched_to ?? 0);

  if (loadError) {
    return <ErrorState message="This part's BOMs could not be loaded." onRetry={() => setLoadAttempt(n => n + 1)} />;
  }

  const partLabel = part?.part_number ?? `Part ${partId}`;

  return (
    <div className="space-y-4">
      <Breadcrumbs
        crumbs={[
          { label: 'Parts', href: '/parts' },
          { label: partLabel, href: `/parts/${partId}?tab=bom` },
          { label: 'Compare BOM revisions' },
        ]}
      />
      <PageHeader
        title={<span className="font-mono tabular-nums">{partLabel}</span>}
        description={`Compare BOM revisions${part?.name ? ` — ${part.name}` : ''}`}
        actions={
          <div className="flex flex-wrap items-center gap-2 print:hidden">
          <Button variant="secondary" size="sm" onClick={() => window.print()}>
            <PrinterIcon className="h-4 w-4 mr-1 inline" aria-hidden="true" />
            Print
          </Button>
          {canExport &&
            [fromBom, toBom].map(
              bom =>
                bom &&
                !sameSide && (
                  <LoadingButton
                    key={bom.id}
                    variant="secondary"
                    size="sm"
                    loading={exportingId === bom.id}
                    loadingText="Exporting…"
                    disabled={exportingId !== null && exportingId !== bom.id}
                    onClick={() => void exportBom(bom)}
                  >
                    <ArrowDownTrayIcon className="h-4 w-4 mr-1 inline" aria-hidden="true" />
                    Export Rev {bom.revision || '—'}
                  </LoadingButton>
                )
            )}
          </div>
        }
      />

      {boms === null ? (
        <div className="card card-compact">
          <p role="status" className="sr-only">Loading bills of materials</p>
          <div aria-hidden="true">
            <SkeletonTable rows={4} columns={4} />
          </div>
        </div>
      ) : boms.length < 2 ? (
        <EmptyState title="Nothing to compare" description="This part has fewer than two BOM revisions." />
      ) : (
        <>
          <div className="flex flex-wrap items-end gap-3 rounded-sm border border-fd-line bg-fd-panel px-3 py-2 print:hidden">
            <div>
              <label htmlFor="bom-compare-from" className="block text-[11px] uppercase tracking-wide text-fd-mute">
                From
              </label>
              <select
                id="bom-compare-from"
                className="input py-1 text-sm min-w-[14rem]"
                value={fromBom ? String(fromBom.id) : ''}
                onChange={e => setParam({ from: e.target.value || null })}
              >
                {boms.map(b => (
                  <option key={b.id} value={b.id}>
                    {bomRevisionLabel(b)}
                  </option>
                ))}
              </select>
            </div>
            <Button
              variant="ghost"
              size="sm"
              aria-label="Swap from and to"
              title="Swap from and to"
              onClick={() => fromBom && toBom && setParam({ from: String(toBom.id), to: String(fromBom.id) })}
            >
              <ArrowsRightLeftIcon className="h-4 w-4" aria-hidden="true" />
            </Button>
            <div>
              <label htmlFor="bom-compare-to" className="block text-[11px] uppercase tracking-wide text-fd-mute">
                To
              </label>
              <select
                id="bom-compare-to"
                className="input py-1 text-sm min-w-[14rem]"
                value={toBom ? String(toBom.id) : ''}
                onChange={e => setParam({ to: e.target.value || null })}
              >
                {boms.map(b => (
                  <option key={b.id} value={b.id}>
                    {bomRevisionLabel(b)}
                  </option>
                ))}
              </select>
            </div>
            <label className="flex items-center gap-2 text-sm text-slate-300 pb-1">
              <input
                type="checkbox"
                checked={showAll}
                onChange={e => setParam({ all: e.target.checked ? '1' : null })}
              />
              Show unchanged lines
            </label>
          </div>

          {sameSide ? (
            <p className="text-sm text-fd-amber" role="status">
              Pick two different revisions to compare.
            </p>
          ) : compareError ? (
            <ErrorState message={compareError} onRetry={() => setCompareAttempt(n => n + 1)} />
          ) : comparing && !result ? (
            <p className="text-sm text-slate-400">Comparing…</p>
          ) : result ? (
            <>
              <div className="flex flex-wrap gap-2 text-xs" data-testid="bom-compare-summary">
                {(['added', 'removed', 'changed', 'unchanged'] as BOMCompareRowStatus[]).map(status => (
                  <span key={status} className={`rounded-sm px-2 py-1 ${summaryChipClass(status, result.summary[status])}`}>
                    {result.summary[status]} {status}
                  </span>
                ))}
                <span className={`rounded-sm px-2 py-1 ${unmatchedCount > 0 ? 'bg-fd-red/15 text-fd-red' : 'bg-fd-green/15 text-fd-green'}`}>
                  {unmatchedCount} not paired
                </span>
              </div>

              <div className="card overflow-hidden p-0">
                <div className="overflow-x-auto">
                  <table className="min-w-full divide-y divide-fd-line" aria-label="BOM revision compare">
                    <thead className="bg-fd-raised">
                      <tr>
                        <th rowSpan={2} className="px-2 py-1.5 text-left text-xs font-medium uppercase text-fd-mute">
                          Change
                        </th>
                        <th
                          colSpan={SIDE_COLUMNS.length}
                          className="border-r border-fd-line px-2 py-1.5 text-left text-xs font-semibold text-fd-body"
                        >
                          From: Rev {result.from_bom.revision || '—'}
                        </th>
                        <th
                          colSpan={SIDE_COLUMNS.length}
                          className="px-2 py-1.5 text-left text-xs font-semibold text-fd-body"
                        >
                          To: Rev {result.to_bom.revision || '—'}
                        </th>
                      </tr>
                      <tr>
                        {(['left', 'right'] as const).flatMap(side =>
                          SIDE_COLUMNS.map((col, index) => (
                            <th
                              key={`${side}-${col.label}`}
                              className={`px-2 py-1 text-left text-[11px] font-medium uppercase text-fd-mute ${
                                side === 'left' && index === SIDE_COLUMNS.length - 1 ? 'border-r border-fd-line' : ''
                              }`}
                            >
                              {col.label}
                            </th>
                          ))
                        )}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800">
                      {visibleRows.length === 0 ? (
                        <tr>
                          <td
                            colSpan={SIDE_COLUMNS.length * 2 + 1}
                            className="px-3 py-6 text-center text-sm text-slate-400"
                          >
                            {rows.length === 0
                              ? 'Neither revision has paired lines.'
                              : 'No differences between these revisions.'}
                          </td>
                        </tr>
                      ) : (
                        visibleRows.map(row => {
                          const changed = new Set(row.changed_fields ?? []);
                          return (
                            <tr
                              key={`${row.status}-${row.key}-${row.from_line?.bom_item_id ?? ''}-${row.to_line?.bom_item_id ?? ''}`}
                              className={ROW_TINT[row.status]}
                            >
                              <td className="px-2 py-1.5">
                                <StatusBadge status={row.status} colorMap={ROW_STATUS_COLORS} />
                              </td>
                              <SideCells line={row.from_line} changed={changed} side="left" />
                              <SideCells line={row.to_line} changed={changed} side="right" />
                            </tr>
                          );
                        })
                      )}
                    </tbody>
                  </table>
                </div>
              </div>

              {unmatched.length > 0 && (
                <section className="space-y-2" aria-label="Lines not paired">
                  <h2 className="text-sm font-semibold text-slate-200">Not paired — check by hand</h2>
                  <p className="text-xs text-slate-400">
                    These lines share a key (find # or item #) that the component does not settle, so the compare lists
                    them side by side instead of guessing which line became which.
                  </p>
                  {unmatched.map(group => (
                    <div key={group.key} className="space-y-2 rounded-sm border border-fd-line bg-fd-panel p-2">
                      <div className="text-xs text-slate-300">
                        <span className="font-semibold">Key {group.key}</span>
                        <span className="text-slate-500"> — {group.reason}</span>
                      </div>
                      <div className="grid gap-2 md:grid-cols-2">
                        <UnmatchedList title={`Rev ${result.from_bom.revision || '—'}`} lines={group.from_lines} />
                        <UnmatchedList title={`Rev ${result.to_bom.revision || '—'}`} lines={group.to_lines} />
                      </div>
                    </div>
                  ))}
                </section>
              )}
            </>
          ) : null}
        </>
      )}

      <div className="print:hidden">
        <Link to={`/parts/${partId}?tab=bom`} className="text-sm text-fd-link hover:underline">
          Back to the part&apos;s BOM
        </Link>
      </div>
    </div>
  );
}
