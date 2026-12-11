/**
 * Unmatched Nest Parts — the office worklist of laser nest parts-table rows a planner still has to
 * decide (PR 6b). Same shape as Untied Laser Nests.
 *
 * A nest report PDF prints the parts it cuts. On import the server proposes, per row, the unit
 * BOM line it cuts — by find number only, and only on an exact, unique hit. Everything else lands
 * here: rows with no part (`unmatched`, the default view) and exact matches nobody has confirmed
 * yet (`proposed`). Scanned PDFs with no text layer have no rows at all (no AI fallback; owner
 * decision Q5) — their parts are a manual job on the work order.
 *
 * What this page does, and what it deliberately does not:
 *
 * 1. **The list is a pure read** (`GET /laser-nests/parts/unmatched`). The candidates it shows are
 *    the matcher re-run on the unit's live BOM — advisory, never a pick.
 * 2. **The only write is one verb a person clicks** — Assign / Confirm on a row
 *    (`PUT /laser-nest-parts/{id}`, version-guarded, required audit, any API token refused).
 *    Non-optimistic: the button holds a loading state, a refusal is shown verbatim, and the list
 *    is re-read after a success.
 * 3. **Nothing is matched by part number or description.** The picker offers the row's
 *    candidates and the unit's BOM lines; the planner chooses.
 * 4. **Office only.** ADMIN / MANAGER / SUPERVISOR (`work_orders:edit`), the endpoint's trio.
 *
 * Filters and page live in the URL so they survive a reload.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { CheckIcon, PuzzlePieceIcon, RectangleStackIcon } from '@heroicons/react/24/outline';
import api from '../services/api';
import { ComboBox, DataTable, FormField, LoadingButton, Tabs, useToast } from '../components/ui';
import type { ComboBoxOption, DataTableColumn, DataTableEmpty } from '../components/ui';
import { MiniStat, MiniStatStrip } from '../components/cockpit';
import { nestPartFlagText, nestPartReasonText } from '../components/laser/nestPartsReview';
import { apiErrorDetail } from '../utils/apiError';
import type {
  NestPartCandidate,
  UnmatchedNestPartListResponse,
  UnmatchedNestPartRow,
  UnmatchedNestPartStatusFilter,
} from '../types/nestParts';

const PAGE_SIZE = 50;

function positiveInt(value: string | null): number | null {
  if (!value || !/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  return parsed > 0 ? parsed : null;
}

function candidateLabel(candidate: NestPartCandidate): string {
  return (
    [candidate.find_number ? `#${candidate.find_number}` : null, candidate.part_number, candidate.part_name]
      .filter(Boolean)
      .join(' — ') || `Part ${candidate.part_id}`
  );
}

/**
 * A row's picker options: its own candidates first (pinned, grouped), then the unit's BOM lines.
 * Deduped by part. The row's current part is always present so a proposed row never renders blank.
 */
export function unmatchedRowOptions(row: UnmatchedNestPartRow, unitLines: NestPartCandidate[]): ComboBoxOption[] {
  const seen = new Set<number>();
  const options: ComboBoxOption[] = [];
  const add = (candidate: NestPartCandidate, group: string) => {
    if (seen.has(candidate.part_id)) return;
    seen.add(candidate.part_id);
    options.push({
      value: String(candidate.part_id),
      label: candidateLabel(candidate),
      hint: candidate.not_laser_cut ? 'Not laser-cut on the BOM' : undefined,
      group,
    });
  };
  if (row.part_id != null) {
    add(
      {
        bom_item_id: 0,
        part_id: row.part_id,
        part_number: row.part_number,
        part_name: row.part_name,
        find_number: row.find_number,
      },
      'Proposed'
    );
  }
  row.candidates.forEach(candidate => add(candidate, 'Candidates'));
  unitLines.forEach(line => add(line, 'Unit BOM'));
  return options;
}

export default function UnmatchedNestParts() {
  const { showToast } = useToast();
  const [searchParams, setSearchParams] = useSearchParams();

  const status: UnmatchedNestPartStatusFilter = searchParams.get('status') === 'proposed' ? 'proposed' : 'unmatched';
  const workOrderId = positiveInt(searchParams.get('work_order_id'));
  const unitPartId = positiveInt(searchParams.get('unit_part_id'));
  const page = positiveInt(searchParams.get('page')) ?? 1;

  const updateParams = useCallback(
    (changes: Record<string, string | null>, options: { resetPage?: boolean } = { resetPage: true }) => {
      setSearchParams(
        previous => {
          const next = new URLSearchParams(previous);
          Object.entries(changes).forEach(([key, value]) => {
            if (value == null || value === '') next.delete(key);
            else next.set(key, value);
          });
          if (options.resetPage !== false && !('page' in changes)) next.delete('page');
          return next;
        },
        { replace: true }
      );
    },
    [setSearchParams]
  );

  const [list, setList] = useState<UnmatchedNestPartListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const request = useRef(0);

  const load = useCallback(async () => {
    const requestId = ++request.current;
    setLoading(true);
    setError(null);
    try {
      const value = await api.getUnmatchedNestParts({
        status,
        work_order_id: workOrderId ?? undefined,
        unit_part_id: unitPartId ?? undefined,
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      });
      if (requestId !== request.current) return;
      setList(value);
    } catch (err) {
      if (requestId !== request.current) return;
      setError(apiErrorDetail(err, "Couldn't load the unmatched nest parts."));
    } finally {
      if (requestId === request.current) setLoading(false);
    }
  }, [status, workOrderId, unitPartId, page]);

  useEffect(() => {
    void load();
  }, [load]);

  // The planner's pick per row (row id -> part id as a string). Cleared on every re-read.
  const [picks, setPicks] = useState<Record<number, string>>({});
  const [pendingId, setPendingId] = useState<number | null>(null);
  useEffect(() => {
    setPicks({});
  }, [list]);

  const unitLinesFor = useCallback(
    (row: UnmatchedNestPartRow): NestPartCandidate[] =>
      row.unit_part_id != null ? (list?.unit_lines?.[String(row.unit_part_id)] ?? []) : [],
    [list]
  );

  const assign = useCallback(
    async (row: UnmatchedNestPartRow, partId: number) => {
      if (pendingId != null) return;
      setPendingId(row.id);
      try {
        const updated = await api.updateLaserNestPart(row.id, { part_id: partId, confirm: true, version: row.version });
        const label = updated.part_number ?? candidateLabel({ bom_item_id: 0, part_id: partId });
        showToast('success', `${label} confirmed for ${row.cnc_number ? `CNC# ${row.cnc_number}` : row.nest_label}.`);
        await load();
      } catch (err) {
        showToast('error', apiErrorDetail(err, 'The part could not be assigned.'));
      } finally {
        setPendingId(null);
      }
    },
    [pendingId, load, showToast]
  );

  const items = useMemo(() => list?.items ?? [], [list]);
  const total = list?.total ?? 0;
  const hasNext = list ? list.offset + list.items.length < list.total : false;
  const hasFilters = workOrderId != null || unitPartId != null;

  const columns: Array<DataTableColumn<UnmatchedNestPartRow>> = [
    {
      key: 'job',
      header: 'Job',
      accessor: row => row.work_order_number,
      render: row => (
        <span className="block min-w-0">
          <Link to={`/work-orders/${row.work_order_id}`} className="font-mono text-sm text-fd-blue hover:underline">
            {row.work_order_number}
          </Link>
          {row.unit_number && <span className="block text-xs text-fd-mute">Unit {row.unit_number}</span>}
        </span>
      ),
    },
    {
      key: 'program',
      header: 'Program',
      accessor: row => row.cnc_number || row.nest_label,
      render: row => (
        <span className="block min-w-0">
          <span className="font-mono text-sm text-fd-ink">{row.cnc_number ? `CNC# ${row.cnc_number}` : row.nest_label}</span>
          {row.revision && <span className="ml-1.5 font-mono text-xs text-fd-mute">Rev {row.revision}</span>}
          <span className="block text-xs text-fd-mute">Row {row.row_index}</span>
        </span>
      ),
    },
    {
      key: 'reference',
      header: 'Reference',
      accessor: row => row.find_number ?? '',
      csv: row => [row.find_number ?? '', row.reference_raw ?? ''].join(' '),
      render: row => {
        const flags = row.flags.map(nestPartFlagText).filter((text): text is string => Boolean(text));
        return (
          <span className="block min-w-0 max-w-[16rem]">
            <span className="font-mono text-sm text-fd-ink">{row.find_number ? `#${row.find_number}` : '—'}</span>
            {row.reference_raw ? (
              <span className="block truncate font-mono text-xs text-fd-mute" title={row.reference_raw}>
                {row.reference_raw}
              </span>
            ) : (
              <span className="block text-xs text-fd-faint">Reference withheld</span>
            )}
            {flags.length > 0 && <span className="block text-[11px] text-fd-amber">{flags.join(' · ')}</span>}
          </span>
        );
      },
    },
    {
      key: 'qty',
      header: <span title="This nest's pieces across all its runs / the whole job's pieces">Nest / job</span>,
      align: 'right',
      accessor: row => row.sheet_qty ?? null,
      csv: row => `${row.sheet_qty ?? ''}/${row.total_qty ?? ''}`,
      render: row => (
        <span className="font-mono text-sm tabular-nums text-fd-body">
          {row.sheet_qty ?? '—'} / {row.total_qty ?? '—'}
          {(row.missing_qty ?? 0) > 0 && (
            <span className="block text-[11px] text-fd-amber">{row.missing_qty} missing</span>
          )}
        </span>
      ),
    },
    {
      key: 'unit',
      header: 'Unit',
      accessor: row => row.unit_part_number ?? '',
      render: row =>
        row.unit_part_id != null ? (
          <Link to={`/parts/${row.unit_part_id}?tab=bom`} className="block min-w-0 text-sm text-fd-blue hover:underline">
            <span className="font-mono">{row.unit_part_number ?? `Part ${row.unit_part_id}`}</span>
            {row.unit_part_name && <span className="block truncate text-xs text-fd-mute">{row.unit_part_name}</span>}
          </Link>
        ) : (
          <span className="text-xs text-fd-amber">No unit</span>
        ),
    },
    {
      key: 'why',
      header: 'Why',
      accessor: row => (row.status === 'proposed' ? 'Exact match, not confirmed' : nestPartReasonText(row.reason)),
      render: row => (
        <span className="block max-w-[12rem] text-xs text-fd-body">
          {row.status === 'proposed' ? 'Exact match, not confirmed' : nestPartReasonText(row.reason)}
        </span>
      ),
    },
    {
      key: 'part',
      header: 'Part',
      csv: row => row.part_number ?? '',
      render: row => {
        const options = unmatchedRowOptions(row, unitLinesFor(row));
        const value = picks[row.id] ?? (row.part_id != null ? String(row.part_id) : '');
        const busy = pendingId === row.id;
        const nestText = row.cnc_number ? `CNC ${row.cnc_number}` : row.nest_label;
        return (
          <span className="flex min-w-[18rem] items-start gap-1.5">
            <span className="min-w-0 flex-1">
              <ComboBox
                ariaLabel={`Part for row ${row.row_index} of ${nestText}`}
                options={options}
                value={value}
                onChange={next => setPicks(prev => ({ ...prev, [row.id]: next }))}
                placeholder={options.length > 0 ? 'Pick the part…' : 'No BOM lines to offer'}
                disabled={busy || options.length === 0}
                className="input !py-1 text-sm"
                noResultsLabel="No BOM line matches"
              />
            </span>
            <LoadingButton
              size="sm"
              loading={busy}
              loadingText="Saving…"
              disabled={!value || (pendingId != null && !busy)}
              onClick={() => void assign(row, Number(value))}
              aria-label={`${row.status === 'proposed' && value === String(row.part_id) ? 'Confirm' : 'Assign'} the part for row ${row.row_index} of ${nestText}`}
            >
              <CheckIcon className="mr-1 h-4 w-4" aria-hidden="true" />
              {row.status === 'proposed' && value === String(row.part_id) ? 'Confirm' : 'Assign'}
            </LoadingButton>
          </span>
        );
      },
    },
  ];

  const empty: DataTableEmpty =
    page > 1
      ? {
          icon: RectangleStackIcon,
          title: 'Nothing on this page',
          description: 'The worklist has fewer rows than this page now — some rows were resolved since.',
          action: { label: 'Back to page 1', onClick: () => updateParams({ page: null }) },
        }
      : hasFilters
        ? {
            icon: RectangleStackIcon,
            title: 'No rows match these filters',
            description: 'Clear the filters to see every open row.',
          }
        : status === 'proposed'
          ? {
              icon: RectangleStackIcon,
              title: 'No proposals waiting',
              description: 'Every exact find-number match has been confirmed.',
            }
          : {
              icon: RectangleStackIcon,
              title: 'Every nest part has a part',
              description: 'No live nest has a parts-table row without a part.',
            };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-start gap-3">
          <PuzzlePieceIcon className="h-7 w-7 flex-shrink-0 text-fd-blue" aria-hidden="true" />
          <div>
            <h1 className="text-2xl font-bold text-fd-ink">Unmatched Nest Parts</h1>
            <p className="max-w-3xl text-sm text-fd-mute">
              Rows of laser nest parts tables with no confirmed part. Only an exact, unique find number on the unit&apos;s
              BOM is ever proposed; pick the rest from the row&apos;s candidates or the unit BOM. A confirmed part shows on
              that part&apos;s Nests tab and on the floor.
            </p>
          </div>
        </div>
        <Link to="/laser-nests/untied" className="text-sm text-fd-blue hover:underline">
          Untied laser nests
        </Link>
      </div>

      <Tabs
        tabs={[
          { id: 'unmatched', label: 'No part', icon: RectangleStackIcon, panelId: 'unmatched-nest-parts-unmatched' },
          { id: 'proposed', label: 'To confirm', icon: CheckIcon, panelId: 'unmatched-nest-parts-proposed' },
        ]}
        activeTab={status}
        onChange={tab => updateParams({ status: tab === 'proposed' ? 'proposed' : null })}
      />

      {hasFilters && (
        <div className="flex flex-wrap items-end gap-3 rounded-sm border border-fd-line bg-fd-panel p-3">
          {workOrderId != null && (
            <FormField label="Job" className="min-w-[10rem]">
              {field => <input {...field} className="input" value={`#${workOrderId}`} readOnly />}
            </FormField>
          )}
          {unitPartId != null && (
            <FormField label="Unit part" className="min-w-[10rem]">
              {field => <input {...field} className="input" value={`#${unitPartId}`} readOnly />}
            </FormField>
          )}
          <button
            type="button"
            className="btn-secondary btn-sm"
            onClick={() => updateParams({ work_order_id: null, unit_part_id: null })}
          >
            Clear filters
          </button>
        </div>
      )}

      <div
        id={`unmatched-nest-parts-${status}`}
        role="tabpanel"
        aria-labelledby={`unmatched-nest-parts-${status}-tab`}
        className="space-y-3"
      >
        <MiniStatStrip className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <MiniStat
            icon={PuzzlePieceIcon}
            iconBg={total > 0 ? 'bg-fd-amber/15' : 'bg-fd-green/15'}
            iconColor={total > 0 ? 'text-fd-amber' : 'text-fd-green'}
            label={status === 'proposed' ? 'Proposals to confirm' : 'Rows with no part'}
            value={loading && !list ? '—' : total.toLocaleString()}
            valueColor={total > 0 ? 'text-fd-amber' : 'text-fd-green'}
            subtitle="Matching the current filters"
          />
          <MiniStat
            icon={RectangleStackIcon}
            iconBg="bg-fd-blue/15"
            iconColor="text-fd-blue"
            label="With a candidate on this page"
            value={loading && !list ? '—' : items.filter(row => row.candidates.length > 0 || row.part_id != null).length}
            subtitle={`Page ${page} · ${PAGE_SIZE} per page`}
          />
        </MiniStatStrip>
        <DataTable<UnmatchedNestPartRow>
          columns={columns}
          data={items}
          rowKey={row => row.id}
          loading={loading}
          error={error ?? false}
          onRetry={() => void load()}
          serverPagination={{
            loading,
            page,
            pageSize: PAGE_SIZE,
            hasNext,
            onPageChange: next => updateParams({ page: next > 1 ? String(next) : null }, { resetPage: false }),
          }}
          csvExport={{ filename: 'unmatched-nest-parts' }}
          empty={empty}
          dense
        />
      </div>
    </div>
  );
}
