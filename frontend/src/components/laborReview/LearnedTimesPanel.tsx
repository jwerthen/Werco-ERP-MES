/**
 * LearnedTimesPanel — Labor Review's "Learned times" tab: the standards Labor AI has
 * learned from completed operations with clean clock-ins (`GET /labor-ai/standards`,
 * labor-review roles, pure read, server-paged, newest sample first).
 *
 * Every number here is a learned statistic with its sample count beside it: "Typical"
 * is the key's centre per unit (for a laser nest, the median of its own jobs' per-sheet
 * rates — never shrunk toward the sheet row, owner ruling A 2026-12-07), "Pooled" the
 * plain total hours ÷ total units over the same jobs, "Usual range" the predictive band,
 * "Confidence" a display-only figure (no gate reads it). Filters live in URL params
 * (prefixed `std_` so they never collide with the Review tab's) and the search box is
 * debounced. The tab opens on laser nests (`std_group` absent = `nest`; `all` = every key).
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { AcademicCapIcon } from '@heroicons/react/24/outline';
import api from '../../services/api';
import { DataTable, type DataTableColumn } from '../ui';
import { useDebouncedValue } from '../../hooks/useDebouncedValue';
import { apiErrorDetail } from '../../utils/apiError';
import { formatCentralDateTime } from '../../utils/centralTime';
import type { WorkCenter } from '../../types';
import {
  LABOR_STANDARD_GROUPS,
  LABOR_STANDARD_GROUP_KINDS,
  LABOR_STANDARD_KEY_KINDS,
  type LaborStandardGroup,
  type LaborStandardKeyKind,
  type LaborStandardsListParams,
  type LaborStandardsListResponse,
  type LaborTimeStandard,
} from '../../types/laborAi';

export const LEARNED_TIMES_PAGE_SIZE = 50;
const SEARCH_MAX = 100;

export const KEY_KIND_LABELS: Record<LaborStandardKeyKind, string> = {
  laser_program: 'Laser program',
  laser_file: 'Laser file',
  laser_sheet_wc: 'Laser sheet',
  laser_wc: 'Laser machine',
  part_op_wc: 'Part · operation · machine',
  part_op: 'Part · operation',
  work_center: 'Work center entries',
};

export const GROUP_LABELS: Record<LaborStandardGroup | 'all', string> = {
  nest: 'Laser nests',
  laser_sheet: 'Laser sheets & machines',
  part: 'Part operations',
  work_center: 'Work center clock length',
  all: 'Everything learned',
};

/** The group the tab opens on (owner ruling A: a nest is judged on its own history). */
export const DEFAULT_STANDARD_GROUP: LaborStandardGroup = 'nest';

const isKeyKind = (value: string | null): value is LaborStandardKeyKind =>
  !!value && (LABOR_STANDARD_KEY_KINDS as readonly string[]).includes(value);

const isGroup = (value: string | null): value is LaborStandardGroup =>
  !!value && (LABOR_STANDARD_GROUPS as readonly string[]).includes(value);

/** The group a key kind belongs to. */
export function groupOfKind(kind: LaborStandardKeyKind): LaborStandardGroup {
  return LABOR_STANDARD_GROUPS.find(group => LABOR_STANDARD_GROUP_KINDS[group].includes(kind)) ?? 'part';
}

/**
 * The group the tab is showing: a valid `std_kind` implies its own group; otherwise
 * `std_group` (`all` = no group); absent or malformed = the default, laser nests.
 */
export function activeStandardGroup(search: URLSearchParams): LaborStandardGroup | 'all' {
  const kind = search.get('std_kind');
  if (isKeyKind(kind)) return groupOfKind(kind);
  const group = search.get('std_group');
  if (group === 'all') return 'all';
  return isGroup(group) ? group : DEFAULT_STANDARD_GROUP;
}

/** The `std_group` URL value for a group: the default is the absent param. */
const groupParam = (group: LaborStandardGroup | 'all'): string | null =>
  group === DEFAULT_STANDARD_GROUP ? null : group;

const positiveInt = (value: string | null): number | undefined => {
  if (!value) return undefined;
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed > 0 ? parsed : undefined;
};

/** Read the standards query from the URL (the `std_` params). Malformed values are dropped. */
export function standardsParamsFromSearch(search: URLSearchParams): LaborStandardsListParams {
  const params: LaborStandardsListParams = { page_size: LEARNED_TIMES_PAGE_SIZE };
  const kind = search.get('std_kind');
  if (isKeyKind(kind)) {
    // A kind is narrower than any group, and always inside its own.
    params.key_kind = kind;
  } else {
    const group = activeStandardGroup(search);
    if (group !== 'all') params.key_group = group;
  }
  const wc = positiveInt(search.get('std_wc'));
  if (wc) params.work_center_id = wc;
  const q = (search.get('std_q') ?? '').trim().slice(0, SEARCH_MAX);
  if (q) params.q = q;
  const minJobs = positiveInt(search.get('std_min'));
  if (minJobs) params.min_jobs = minJobs;
  params.page = positiveInt(search.get('std_page')) ?? 1;
  return params;
}

/**
 * Hours per unit as a reader expects it: minutes under an hour ("2.6 min/sheet"),
 * hours otherwise ("1.25 h/unit"). `unit` is the standard's own unit word.
 */
export function formatPerUnit(hours: number | null | undefined, unit: string): string {
  if (hours == null || !Number.isFinite(hours)) return '—';
  const minutes = hours * 60;
  if (minutes < 60) return `${minutes.toFixed(minutes < 10 ? 1 : 0)} min/${unit}`;
  return `${hours.toFixed(2)} h/${unit}`;
}

const UNIT_PLURALS: Record<string, string> = { sheet: 'sheets', unit: 'units', entry: 'entries' };

/** "22 sheets", "1 sheet", "7.5 units" — a pooled unit count with its own unit word. */
export function unitCountText(count: number | null | undefined, unit: string): string {
  if (count == null || !Number.isFinite(count)) return '—';
  const shown = Number.isInteger(count) ? String(count) : count.toFixed(1);
  const word = count === 1 ? unit : (UNIT_PLURALS[unit] ?? `${unit}s`);
  return `${shown} ${word}`;
}

const hoursText = (hours: number | null | undefined) =>
  hours == null || !Number.isFinite(hours)
    ? '—'
    : hours < 1
      ? `${Math.round(hours * 60)} min`
      : `${hours.toFixed(2)} h`;

/**
 * A laser key's sheet descriptors as a labelled line ("Material A36 · Thickness 0.250 ·
 * Sheet 60x120"); null for non-laser keys and for a laser key learned with none. The label
 * already carries the values unlabelled — this names which is which.
 */
export function sheetDescriptorText(
  row: Pick<LaborTimeStandard, 'key_kind' | 'material' | 'thickness' | 'sheet_size'>
): string | null {
  if (!String(row.key_kind).startsWith('laser_')) return null;
  const parts: string[] = [];
  const material = (row.material ?? '').trim();
  const thickness = (row.thickness ?? '').trim();
  const sheet = (row.sheet_size ?? '').trim();
  if (material) parts.push(`Material ${material}`);
  if (thickness) parts.push(`Thickness ${thickness}`);
  if (sheet) parts.push(`Sheet ${sheet}`);
  return parts.length > 0 ? parts.join(' · ') : null;
}

/** "Typical" for a row: per-unit rate, or entry length for the work-center kind. */
function typicalText(row: LaborTimeStandard): string {
  if (row.key_kind === 'work_center')
    return row.entry_hours_median != null ? `${hoursText(row.entry_hours_median)}/entry` : '—';
  return formatPerUnit(row.hours_per_unit, row.unit);
}

/** "Pooled": total hours ÷ total units over the jobs kept (the plain arithmetic beside the centre). */
function pooledText(row: LaborTimeStandard): string {
  return formatPerUnit(row.pooled_hours_per_unit, row.unit);
}

/** "3.10 h ÷ 22 sheets" — the division behind the pooled rate (tooltip / screen reader). */
export function pooledMathText(
  row: Pick<LaborTimeStandard, 'hours_total' | 'units_total' | 'unit' | 'pooled_hours_per_unit' | 'totals_jobs'>
): string | null {
  if (row.hours_total == null || !row.units_total || row.pooled_hours_per_unit == null) return null;
  const jobs = row.totals_jobs != null ? ` over ${row.totals_jobs} ${row.totals_jobs === 1 ? 'job' : 'jobs'}` : '';
  return `${row.hours_total.toFixed(2)} h ÷ ${unitCountText(row.units_total, row.unit)}${jobs} = ${formatPerUnit(
    row.pooled_hours_per_unit,
    row.unit
  )}`;
}

function rangeText(row: LaborTimeStandard): string {
  if (row.key_kind === 'work_center') {
    return row.entry_hours_p90 != null ? `up to ${hoursText(row.entry_hours_p90)} (p90)` : '—';
  }
  if (row.band_low_per_unit == null || row.band_high_per_unit == null) return '—';
  return `${formatPerUnit(row.band_low_per_unit, row.unit)} – ${formatPerUnit(row.band_high_per_unit, row.unit)}`;
}

function setupText(row: LaborTimeStandard): string {
  // Setup is only used once at least two jobs carried a setup entry.
  if (row.setup_hours_median == null || row.n_setup_jobs < 2) return '—';
  return `${hoursText(row.setup_hours_median)} (${row.n_setup_jobs} jobs)`;
}

export interface LearnedTimesPanelProps {
  workCenters: WorkCenter[];
}

export function LearnedTimesPanel({ workCenters }: LearnedTimesPanelProps) {
  const [searchParams, setSearchParams] = useSearchParams();
  const query = useMemo(() => standardsParamsFromSearch(searchParams), [searchParams]);
  const group = useMemo(() => activeStandardGroup(searchParams), [searchParams]);
  const kindOptions = group === 'all' ? LABOR_STANDARD_KEY_KINDS : LABOR_STANDARD_GROUP_KINDS[group];
  const queryKey = JSON.stringify(query);

  const [data, setData] = useState<LaborStandardsListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const requestSeq = useRef(0);

  // The search box is local state; only its debounced value reaches the URL (and the server).
  const [search, setSearch] = useState(query.q ?? '');
  const debouncedSearch = useDebouncedValue(search, 300);

  const updateParams = useCallback(
    (changes: Record<string, string | null>) => {
      setSearchParams(
        prev => {
          const next = new URLSearchParams(prev);
          Object.entries(changes).forEach(([key, value]) => {
            if (value === null || value === '') next.delete(key);
            else next.set(key, value);
          });
          if (!('std_page' in changes)) next.delete('std_page');
          return next;
        },
        { replace: true }
      );
    },
    [setSearchParams]
  );

  // The URL's search is read through a ref: re-running this effect when the URL
  // changes (a page turn, another filter) would fight the box the person is typing in.
  const urlSearchRef = useRef(query.q ?? '');
  urlSearchRef.current = query.q ?? '';
  useEffect(() => {
    const trimmed = debouncedSearch.trim().slice(0, SEARCH_MAX);
    if (trimmed === urlSearchRef.current) return;
    updateParams({ std_q: trimmed || null });
  }, [debouncedSearch, updateParams]);

  const load = useCallback(async (params: LaborStandardsListParams) => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setLoadError(null);
    try {
      const response = await api.listLaborStandards(params);
      if (seq !== requestSeq.current) return;
      setData(response);
    } catch (err) {
      if (seq !== requestSeq.current) return;
      setLoadError(apiErrorDetail(err, 'Could not load learned times.'));
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(JSON.parse(queryKey) as LaborStandardsListParams);
  }, [load, queryKey]);

  const workCenterName = useCallback(
    (row: LaborTimeStandard) =>
      row.work_center_name ?? workCenters.find(wc => wc.id === row.work_center_id)?.name ?? null,
    [workCenters]
  );

  const columns = useMemo<Array<DataTableColumn<LaborTimeStandard>>>(
    () => [
      {
        key: 'kind',
        header: 'Kind',
        sortable: false,
        accessor: row => (isKeyKind(row.key_kind) ? KEY_KIND_LABELS[row.key_kind] : row.key_kind),
      },
      {
        key: 'label',
        header: 'What',
        sortable: false,
        accessor: row => row.label,
        csv: row => {
          const sheet = sheetDescriptorText(row);
          return sheet ? `${row.label} (${sheet})` : row.label;
        },
        render: row => {
          const sheet = sheetDescriptorText(row);
          return (
            <div className="min-w-0">
              <span className="font-medium text-slate-200">{row.label}</span>
              {sheet && (
                <div data-testid="learned-time-sheet" className="text-xs text-slate-400">
                  {sheet}
                </div>
              )}
            </div>
          );
        },
      },
      {
        key: 'work_center',
        header: 'Work center',
        sortable: false,
        accessor: row => workCenterName(row) ?? '',
        render: row => workCenterName(row) ?? <span className="text-slate-500">—</span>,
      },
      {
        key: 'jobs',
        header: 'Jobs',
        align: 'right',
        sortable: false,
        accessor: row => row.n_jobs,
        render: row => (
          <span className="tabular-nums">
            {row.key_kind === 'work_center' ? row.n_entries : row.n_jobs}
            {row.inconsistent && (
              <span
                className="ml-1 rounded-sm border border-fd-amber/50 px-1 text-[10px] text-amber-200"
                title="Few samples that disagree by more than 2×; Labor AI uses the smaller ones."
              >
                mixed
              </span>
            )}
          </span>
        ),
      },
      { key: 'typical', header: 'Typical', sortable: false, accessor: row => typicalText(row) },
      {
        key: 'pooled',
        header: 'Pooled',
        sortable: false,
        accessor: row => pooledText(row),
        render: row => {
          const math = pooledMathText(row);
          return (
            <span className="tabular-nums" title={math ?? undefined}>
              {pooledText(row)}
              {math && <span className="sr-only"> ({math})</span>}
            </span>
          );
        },
      },
      {
        key: 'units_total',
        header: 'Total',
        align: 'right',
        sortable: false,
        accessor: row => unitCountText(row.units_total, row.unit),
        render: row => <span className="tabular-nums">{unitCountText(row.units_total, row.unit)}</span>,
      },
      {
        key: 'hours_total',
        header: 'Total hours',
        align: 'right',
        sortable: false,
        accessor: row => hoursText(row.hours_total),
        render: row => <span className="tabular-nums">{hoursText(row.hours_total)}</span>,
      },
      { key: 'range', header: 'Usual range', sortable: false, accessor: row => rangeText(row) },
      { key: 'setup', header: 'Setup', sortable: false, accessor: row => setupText(row) },
      {
        key: 'confidence',
        header: 'Confidence',
        align: 'right',
        sortable: false,
        accessor: row => (Number.isFinite(row.confidence) ? `${Math.round(row.confidence * 100)}%` : '—'),
      },
      {
        key: 'last_run',
        header: 'Last run',
        sortable: false,
        className: 'whitespace-nowrap',
        accessor: row => (row.last_sample_at ? formatCentralDateTime(row.last_sample_at) : '—'),
      },
    ],
    [workCenterName]
  );

  const filtered = query.key_kind != null || query.work_center_id != null || query.q != null || query.min_jobs != null;
  const emptyState =
    group === 'all' && !filtered
      ? {
          icon: AcademicCapIcon,
          title: 'Nothing learned yet — Labor AI needs completed operations with clean clock-ins.',
          description: 'Learned times appear after the nightly learn (or an Admin’s Run now in Admin → Labor AI).',
        }
      : {
          icon: AcademicCapIcon,
          title:
            group === 'nest' && !filtered
              ? 'No laser nest has a learned time yet.'
              : 'No learned times match these filters.',
          description: `A time is learned once its jobs complete with clean clock-ins. Choose “${GROUP_LABELS.all}” to see every learned time.`,
        };

  return (
    <div className="space-y-3">
      <p className="text-sm text-slate-400">
        What Labor AI has learned from completed operations with clean clock-ins. Every figure shows how many jobs it
        came from; Labor AI fills blank estimates and checks entries only once a time has enough history. A laser nest
        is judged only on its own runs at its own laser, per sheet.
      </p>
      <div className="rounded-sm border border-fd-line bg-fd-panel p-3">
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <label htmlFor="std-search" className="label">
              Search
            </label>
            <input
              id="std-search"
              type="search"
              className="input"
              maxLength={SEARCH_MAX}
              placeholder="CNC number, part, material…"
              value={search}
              onChange={event => setSearch(event.target.value)}
            />
          </div>
          <div>
            <label htmlFor="std-group" className="label">
              Show
            </label>
            <select
              id="std-group"
              className="input"
              value={group}
              onChange={event => {
                const next = event.target.value as LaborStandardGroup | 'all';
                updateParams({ std_group: groupParam(next), std_kind: null });
              }}
            >
              {LABOR_STANDARD_GROUPS.map(value => (
                <option key={value} value={value}>
                  {GROUP_LABELS[value]}
                </option>
              ))}
              <option value="all">{GROUP_LABELS.all}</option>
            </select>
          </div>
          <div>
            <label htmlFor="std-kind" className="label">
              Kind
            </label>
            <select
              id="std-kind"
              className="input"
              value={query.key_kind ?? ''}
              onChange={event => {
                const kind = event.target.value;
                // Pin the group with the kind, so clearing the kind later stays in that group.
                updateParams({
                  std_kind: kind || null,
                  std_group: isKeyKind(kind) ? groupParam(groupOfKind(kind)) : groupParam(group),
                });
              }}
            >
              <option value="">All kinds</option>
              {kindOptions.map(kind => (
                <option key={kind} value={kind}>
                  {KEY_KIND_LABELS[kind]}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="std-wc" className="label">
              Work center
            </label>
            <select
              id="std-wc"
              className="input"
              value={query.work_center_id ?? ''}
              onChange={event => updateParams({ std_wc: event.target.value || null })}
            >
              <option value="">All work centers</option>
              {workCenters.map(wc => (
                <option key={wc.id} value={wc.id}>
                  {wc.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="std-min" className="label">
              At least (jobs)
            </label>
            <select
              id="std-min"
              className="input"
              value={query.min_jobs ?? ''}
              onChange={event => updateParams({ std_min: event.target.value || null })}
            >
              <option value="">Any</option>
              <option value="2">2</option>
              <option value="3">3</option>
              <option value="5">5</option>
              <option value="10">10</option>
            </select>
          </div>
        </div>
      </div>
      <DataTable<LaborTimeStandard>
        columns={columns}
        data={data?.items ?? []}
        rowKey={row => row.id}
        loading={loading && !data}
        error={loadError ?? false}
        onRetry={() => void load(query)}
        dense
        csvExport={{ filename: 'learned-times.csv' }}
        serverPagination={{
          loading,
          page: query.page ?? 1,
          pageSize: LEARNED_TIMES_PAGE_SIZE,
          hasNext: data?.has_next ?? false,
          onPageChange: page => updateParams({ std_page: page > 1 ? String(page) : null }),
        }}
        toolbarStart={
          <span className="text-xs tabular-nums text-slate-400">
            {data ? `${data.total} learned ${data.total === 1 ? 'time' : 'times'}` : ''}
          </span>
        }
        empty={emptyState}
      />
    </div>
  );
}

export default LearnedTimesPanel;
