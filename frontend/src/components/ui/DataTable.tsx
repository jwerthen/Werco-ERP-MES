/**
 * DataTable<T>
 *
 * Generic, instrument-panel-styled data table that standardizes the shared table
 * behaviors across the app: client-side sort, client- or server-side pagination,
 * row click-through, row selection + bulk actions, CSV export, sticky header,
 * responsive mobile cards, and the Batch-3 loading / error / empty states routed
 * through the shared <Skeleton> / <ErrorState> / <EmptyState> primitives.
 *
 * Styling matches the existing `.table` / `.table-container` chrome (sharp
 * corners, hairline `--fd-line` borders, mono uppercase headers, dense rows).
 *
 * Sorting and pagination are pure: they never mutate the `data` prop.
 *
 * See WorkOrders.tsx for the reference migration / copy-paste usage.
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  ArrowDownTrayIcon,
} from '@heroicons/react/24/outline';
import { Skeleton } from './Skeleton';
import { ErrorState } from './ErrorState';
import { EmptyState } from './EmptyState';
import { MobileDataList } from './MobileDataCard';
import { escapeCsvField } from '../../utils/csv';

export type SortDir = 'asc' | 'desc';
export type ColumnAlign = 'left' | 'right' | 'center';

export interface DataTableColumn<T> {
  /** Stable key — used for sort state, aria, React keys. */
  key: string;
  /** Header cell content. */
  header: React.ReactNode;
  /** Cell renderer. Falls back to `accessor` (then '') when omitted. */
  render?: (row: T) => React.ReactNode;
  /** Primitive value for client-side sort + CSV when no `csv()` is given. */
  accessor?: (row: T) => string | number | null;
  /** Enable header click-to-sort (asc → desc → none). */
  sortable?: boolean;
  align?: ColumnAlign;
  /** Extra classes on the <td>. */
  className?: string;
  /** Extra classes on the <th>. */
  headerClassName?: string;
  /** Value for the CSV cell. Overrides `accessor`/`render` for export. */
  csv?: (row: T) => string | number;
  /**
   * Export this one on-screen column as SEVERAL CSV columns. For a cell that stacks
   * two fields (a part number over its customer, a due date over progress), so the
   * spreadsheet keeps one field per column. Overrides `csv` / `accessor` for export.
   */
  csvColumns?: Array<{ header: string; value: (row: T) => string | number }>;
}

export interface DataTableEmpty {
  icon?: React.ComponentType<{ className?: string }>;
  title: string;
  description?: string;
  action?: { label: string; onClick: () => void };
}

export interface DataTableSelection<K extends string | number = string | number> {
  selectedKeys: Set<K>;
  onChange: (keys: Set<K>) => void;
  /**
   * When select-all cannot add the remaining visible rows (for example a parent
   * cap), a header click on a partial selection clears those rows instead of
   * requesting the same incomplete select-all again.
   */
  selectAllSaturated?: (selectableKeys: K[]) => boolean;
}

export interface DataTableServerPagination {
  loading?: boolean;
  page: number;
  pageSize: number;
  hasNext: boolean;
  onPageChange: (page: number) => void;
}

export interface DataTableGroupBy<T> {
  /** Group key for a row, e.g. `(wc) => wc.work_center_type`. */
  key: (row: T) => string;
  /** Curated group order; groups not listed fall after, alphabetically. */
  order?: string[];
  /** Group-header cell content (label + count). Defaults to a humanized key + count. */
  header?: (groupKey: string, rows: T[]) => React.ReactNode;
}

export interface DataTableProps<T> {
  columns: Array<DataTableColumn<T>>;
  /** Keep hidden columns available as sort keys for a saved table layout. */
  sortColumns?: Array<DataTableColumn<T>>;
  data: T[];
  rowKey: (row: T) => string | number;
  onRowClick?: (row: T) => void;
  loading?: boolean;
  error?: boolean | string;
  onRetry?: () => void;
  empty?: DataTableEmpty;
  defaultSort?: { key: string; dir: SortDir };
  sort?: { key: string; dir: SortDir } | null;
  onSortChange?: (sort: { key: string; dir: SortDir } | null) => void;
  /** Client-side page size. Ignored when `serverPagination` is set. */
  pageSize?: number;
  serverPagination?: DataTableServerPagination;
  /** Rows are already ordered by the server; an outer pager owns grouped navigation. */
  manualSorting?: boolean;
  /**
   * Partition rows into ordered groups, each preceded by a full-width section
   * header row. Sorting applies WITHIN each group (group order stays fixed) and
   * client pagination is disabled (all groups render). Not combinable with
   * `serverPagination`. When set with `mobileCards`, each group renders as a
   * mobile section with the same header. CSV exports all rows flat.
   */
  groupBy?: DataTableGroupBy<T>;
  selection?: DataTableSelection;
  /**
   * Which rows can be selected. A row this returns false for renders NO checkbox
   * (an empty cell keeps the column aligned) and is left out of select-all: the
   * header checkbox's checked / indeterminate state is computed over the
   * selectable visible rows only, and it is disabled when none are selectable.
   * Omitted = every visible row is selectable (the pre-existing behavior).
   */
  isRowSelectable?: (row: T) => boolean;
  /** Accessible name of a row's checkbox. Defaults to `Select row {rowKey}`. */
  rowSelectionLabel?: (row: T) => string;
  /** Accessible name of the header select-all checkbox. Defaults to `Select all rows`. */
  selectAllLabel?: string;
  bulkActions?: React.ReactNode;
  /** Optional page filters beside the existing export control. */
  toolbarStart?: React.ReactNode;
  csvExport?: { filename: string; label?: string };
  stickyHeader?: boolean;
  dense?: boolean;
  /**
   * `table-layout: fixed`: column widths come from each column's `headerClassName`
   * (e.g. `w-40`) and never from cell content, so a long value truncates inside its
   * cell instead of widening the table past the screen. Columns without a width
   * share what is left.
   */
  fixedLayout?: boolean;
  className?: string;
  /** Render a row as a mobile card below the md breakpoint instead of scrolling the table. */
  mobileCards?: (row: T) => React.ReactNode;
  /** Optional extra classes per row (the <tr>), e.g. to dim inactive/soft-deleted rows. */
  rowClassName?: (row: T) => string;
}

const alignClass: Record<ColumnAlign, string> = {
  left: 'text-left',
  right: 'text-right',
  center: 'text-center',
};

function compareValues(a: string | number | null, b: string | number | null): number {
  if (a === b) return 0;
  if (a === null || a === undefined) return -1;
  if (b === null || b === undefined) return 1;
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  return String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: 'base' });
}

function csvCellValue<T>(col: DataTableColumn<T>, row: T): string | number {
  if (col.csv) return col.csv(row);
  if (col.accessor) {
    const v = col.accessor(row);
    return v === null || v === undefined ? '' : v;
  }
  return '';
}

/**
 * Partition rows into ordered groups for `groupBy`.
 * Groups listed in `order` come first in that order; any leftover groups follow
 * alphabetically. Row order within each group is preserved from `rows`.
 */
export function partitionGroups<T>(
  rows: T[],
  keyOf: (row: T) => string,
  order?: string[]
): Array<{ key: string; rows: T[] }> {
  const byKey = new Map<string, T[]>();
  rows.forEach((row) => {
    const k = keyOf(row);
    const bucket = byKey.get(k);
    if (bucket) bucket.push(row);
    else byKey.set(k, [row]);
  });

  const orderedKeys: string[] = [];
  const seen = new Set<string>();
  (order ?? []).forEach((k) => {
    if (byKey.has(k) && !seen.has(k)) {
      orderedKeys.push(k);
      seen.add(k);
    }
  });
  const leftover = Array.from(byKey.keys())
    .filter((k) => !seen.has(k))
    .sort((a, b) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' }));

  return [...orderedKeys, ...leftover].map((k) => ({ key: k, rows: byKey.get(k)! }));
}

/** Title-case a snake/lower group key for labels + aria. */
function humanizeGroupKey(key: string): string {
  return key.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

/** Default group-header content: humanized key + a row count. */
function defaultGroupHeader(groupKey: string, rows: unknown[]): React.ReactNode {
  const label = humanizeGroupKey(groupKey);
  return (
    <span className="inline-flex items-center gap-2">
      <span>{label}</span>
      <span className="text-fd-mute tabular-nums">
        {rows.length} row{rows.length !== 1 ? 's' : ''}
      </span>
    </span>
  );
}

/**
 * Serialize columns + rows to CSV. Cells go through the shared `escapeCsvField`
 * (utils/csv.ts), which neutralizes spreadsheet formula triggers before applying
 * RFC 4180 quoting — tenant-supplied text lands in these cells.
 */
export function buildCsv<T>(columns: Array<DataTableColumn<T>>, rows: T[]): string {
  const exportable = columns.flatMap((c) =>
    c.csvColumns
      ? c.csvColumns
      : c.csv || c.accessor
      ? [{ header: typeof c.header === 'string' ? c.header : c.key, value: (row: T) => csvCellValue(c, row) }]
      : []
  );
  const headerLine = exportable.map((c) => escapeCsvField(c.header)).join(',');
  const dataLines = rows.map((row) =>
    exportable.map((c) => escapeCsvField(c.value(row))).join(',')
  );
  return [headerLine, ...dataLines].join('\n');
}

export function DataTable<T>({
  columns,
  sortColumns,
  data,
  rowKey,
  onRowClick,
  loading = false,
  error = false,
  onRetry,
  empty,
  defaultSort,
  sort: controlledSort,
  onSortChange,
  pageSize,
  serverPagination,
  manualSorting = false,
  groupBy,
  selection,
  isRowSelectable,
  rowSelectionLabel,
  selectAllLabel = 'Select all rows',
  bulkActions,
  toolbarStart,
  csvExport,
  stickyHeader = false,
  dense = false,
  fixedLayout = false,
  className = '',
  mobileCards,
  rowClassName,
}: DataTableProps<T>) {
  const [localSort, setLocalSort] = useState<{ key: string; dir: SortDir } | null>(
    defaultSort ?? null
  );
  const sort = controlledSort === undefined ? localSort : controlledSort;
  const [clientPage, setClientPage] = useState(1);

  const columnByKey = useMemo(() => {
    const map = new Map<string, DataTableColumn<T>>();
    (sortColumns || columns).forEach((c) => map.set(c.key, c));
    return map;
  }, [columns, sortColumns]);

  // Pure sort applied to an arbitrary row set (never mutates its input).
  const sortRows = useCallback(
    (rows: T[]): T[] => {
      if (serverPagination || manualSorting || !sort) return rows;
      const col = columnByKey.get(sort.key);
      if (!col?.accessor) return rows;
      const copy = [...rows];
      copy.sort((a, b) => {
        const cmp = compareValues(col.accessor!(a), col.accessor!(b));
        return sort.dir === 'asc' ? cmp : -cmp;
      });
      return copy;
    },
    [serverPagination, manualSorting, sort, columnByKey]
  );

  // ---- Grouping (additive). When set, rows partition into ordered groups and
  // sorting applies within each group; the group order itself stays fixed. ----
  const groups = useMemo(() => {
    if (!groupBy) return null;
    return partitionGroups(data, groupBy.key, groupBy.order).map((g) => ({
      ...g,
      rows: sortRows(g.rows),
    }));
  }, [groupBy, data, sortRows]);

  // ---- Sorting (client only; server pagination disables it) ----
  // When grouped, the flat sorted set is the group-ordered concatenation (used
  // for CSV export and selection book-keeping); otherwise it's the plain sort.
  const sortedData = useMemo(() => {
    if (groups) return groups.flatMap((g) => g.rows);
    return sortRows(data);
  }, [groups, sortRows, data]);

  // ---- Pagination ----
  // Grouping renders all groups; client pagination is disabled when grouped.
  const usingClientPagination =
    !serverPagination && !groupBy && !!pageSize && pageSize > 0;
  const totalRows = sortedData.length;
  const totalPages = usingClientPagination
    ? Math.max(1, Math.ceil(totalRows / (pageSize as number)))
    : 1;
  const safeClientPage = Math.min(clientPage, totalPages);

  // Keep clientPage in range when the data set shrinks (e.g. a filter is applied),
  // so the next Prev/Next click computes from the clamped page, not a stale one.
  useEffect(() => {
    if (clientPage > totalPages) setClientPage(totalPages);
  }, [clientPage, totalPages]);

  const pagedData = useMemo(() => {
    if (!usingClientPagination) return sortedData;
    const start = (safeClientPage - 1) * (pageSize as number);
    return sortedData.slice(start, start + (pageSize as number));
  }, [usingClientPagination, sortedData, safeClientPage, pageSize]);

  const visibleRows = serverPagination ? data : groups ? sortedData : pagedData;

  const handleSort = useCallback(
    (key: string) => {
      setClientPage(1);
      const next = !sort || sort.key !== key ? { key, dir: 'asc' as const }
        : sort.dir === 'asc' ? { key, dir: 'desc' as const } : null;
      setLocalSort(next);
      onSortChange?.(next);
    },
    [sort, onSortChange]
  );

  // ---- Selection ----
  // Select-all acts on the selectable visible rows only; with no `isRowSelectable`
  // that is every visible row, exactly as before the predicate existed.
  const selectableKeys = useMemo(
    () =>
      (isRowSelectable ? visibleRows.filter((r) => isRowSelectable(r)) : visibleRows).map((r) =>
        rowKey(r)
      ),
    [visibleRows, rowKey, isRowSelectable]
  );
  const allVisibleSelected =
    !!selection &&
    selectableKeys.length > 0 &&
    selectableKeys.every((k) => selection.selectedKeys.has(k));
  const someVisibleSelected =
    !!selection && selectableKeys.some((k) => selection.selectedKeys.has(k));

  const toggleRow = useCallback(
    (key: string | number) => {
      if (!selection) return;
      const next = new Set(selection.selectedKeys);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      selection.onChange(next);
    },
    [selection]
  );

  const toggleAll = useCallback(() => {
    if (!selection) return;
    const next = new Set(selection.selectedKeys);
    const clearVisible =
      allVisibleSelected ||
      (someVisibleSelected && !!selection.selectAllSaturated?.(selectableKeys));
    if (clearVisible) {
      selectableKeys.forEach((k) => next.delete(k));
    } else {
      selectableKeys.forEach((k) => next.add(k));
    }
    selection.onChange(next);
  }, [selection, allVisibleSelected, someVisibleSelected, selectableKeys]);

  // ---- CSV export ----
  const handleExport = useCallback(() => {
    if (!csvExport) return;
    // Client mode: export the full sorted set (all pages). Server mode: only the
    // current page is loaded in memory, so export that (the button reads "Export page").
    const rows = serverPagination ? data : sortedData;
    const csv = buildCsv(columns, rows);
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = csvExport.filename.endsWith('.csv')
      ? csvExport.filename
      : `${csvExport.filename}.csv`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  }, [csvExport, serverPagination, data, sortedData, columns]);

  // Compact by default (owner, 2026-12-09: every table should fit more rows on a
  // screen); `dense` is tighter still for the long ledger-style lists.
  const cellPad = dense ? 'px-2 py-1.5' : 'px-3 py-2';
  const headPad = dense ? 'px-2 py-1.5' : 'px-3 py-2';

  // ---- Toolbar (export + bulk actions) ----
  const hasSelection = !!selection && selection.selectedKeys.size > 0;
  const showToolbar = !!toolbarStart || !!csvExport || (hasSelection && !!bulkActions);

  const toolbar = showToolbar ? (
    <div className={`flex items-center justify-between gap-3 mb-2 ${toolbarStart ? 'flex-wrap' : ''}`}>
      <div className={`flex items-center gap-2 min-w-0 ${toolbarStart ? 'flex-1 flex-wrap' : ''}`}>
        {toolbarStart}
        {hasSelection && bulkActions ? (
          <div className="flex items-center gap-2 min-w-0">
            <span className="text-xs font-mono uppercase tracking-wider text-fd-mute tabular-nums whitespace-nowrap">
              {selection!.selectedKeys.size} selected
            </span>
            {bulkActions}
          </div>
        ) : null}
      </div>
      {csvExport && (
        <button
          type="button"
          onClick={handleExport}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-mono font-semibold uppercase tracking-wider text-slate-300 border border-fd-line rounded-sm hover:bg-slate-700/40 transition-colors duration-150 shrink-0"
        >
          <ArrowDownTrayIcon className="h-4 w-4" aria-hidden="true" />
          {csvExport?.label || (serverPagination ? 'Export page' : 'Export CSV')}
        </button>
      )}
    </div>
  ) : null;

  // ---- Body content (error / loading / empty / rows) ----
  const isError = error !== false && error !== undefined && error !== '';
  const isEmpty = !loading && !isError && visibleRows.length === 0;

  // Error: replace the table body entirely.
  if (isError) {
    return (
      <div className={className}>
        <ErrorState
          message={typeof error === 'string' ? error : "Couldn't load this data."}
          onRetry={onRetry}
        />
      </div>
    );
  }

  const renderHeader = () => (
    <thead className={stickyHeader ? 'sticky top-0 z-10' : undefined}>
      <tr>
        {selection && (
          <th scope="col" className={`${headPad} w-10`}>
            <input
              type="checkbox"
              className="checkbox"
              aria-label={selectAllLabel}
              checked={allVisibleSelected}
              // Only when a predicate is in play: without one the header keeps its
              // pre-existing always-enabled behavior.
              disabled={!!isRowSelectable && selectableKeys.length === 0}
              ref={(el) => {
                if (el) el.indeterminate = !allVisibleSelected && someVisibleSelected;
              }}
              onChange={toggleAll}
            />
          </th>
        )}
        {columns.map((col) => {
          const isSorted = sort?.key === col.key;
          const ariaSort: React.AriaAttributes['aria-sort'] = isSorted
            ? sort!.dir === 'asc'
              ? 'ascending'
              : 'descending'
            : col.sortable
            ? 'none'
            : undefined;
          return (
            <th
              key={col.key}
              scope="col"
              aria-sort={ariaSort}
              className={`${headPad} font-mono uppercase ${alignClass[col.align ?? 'left']} ${
                col.headerClassName ?? ''
              }`}
              style={{ fontSize: '0.68rem', letterSpacing: '0.1em' }}
            >
              {col.sortable ? (
                <button
                  type="button"
                  onClick={() => handleSort(col.key)}
                  className={`inline-flex items-center gap-1 font-mono uppercase tracking-[0.1em] hover:text-slate-200 transition-colors ${
                    isSorted ? 'text-slate-200' : 'text-fd-mute'
                  } ${col.align === 'right' ? 'flex-row-reverse' : ''}`}
                >
                  <span>{col.header}</span>
                  <span aria-hidden="true" className="text-[0.6rem] w-2">
                    {isSorted ? (sort!.dir === 'asc' ? '▲' : '▼') : ''}
                  </span>
                </button>
              ) : (
                col.header
              )}
            </th>
          );
        })}
      </tr>
    </thead>
  );

  const renderLoadingRows = () => {
    const skeletonRows = pageSize && pageSize <= 25 ? pageSize : 8;
    return (
      <tbody>
        {Array.from({ length: skeletonRows }).map((_, r) => (
          <tr key={r} className="animate-pulse">
            {selection && (
              <td className={cellPad}>
                <Skeleton className="h-4 w-4" />
              </td>
            )}
            {columns.map((col) => (
              <td key={col.key} className={`${cellPad} ${alignClass[col.align ?? 'left']}`}>
                <Skeleton className="h-4 w-full max-w-[8rem]" />
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    );
  };

  // Total rendered columns (selection checkbox + data columns) — for group-header colSpan.
  const totalCols = columns.length + (selection ? 1 : 0);

  const renderRow = (row: T) => {
    const key = rowKey(row);
    const selectable = !isRowSelectable || isRowSelectable(row);
    const selected = !!selection && selectable && selection.selectedKeys.has(key);
    return (
      <tr
        key={key}
        onClick={onRowClick ? () => onRowClick(row) : undefined}
        className={`${onRowClick ? 'cursor-pointer' : ''} ${
          selected ? 'bg-werco-navy-600/10' : ''
        } ${rowClassName ? rowClassName(row) : ''}`}
      >
        {selection &&
          (selectable ? (
            <td className={cellPad} onClick={(e) => e.stopPropagation()}>
              <input
                type="checkbox"
                className="checkbox"
                aria-label={rowSelectionLabel ? rowSelectionLabel(row) : `Select row ${key}`}
                checked={selected}
                onChange={() => toggleRow(key)}
              />
            </td>
          ) : (
            // Not selectable: no checkbox at all (a disabled one would need a
            // per-row reason the table cannot know). The cell keeps the column
            // aligned, lets a click fall through to `onRowClick`, and tells a
            // screen reader why the selection column is blank on this row.
            <td className={cellPad}>
              <span className="sr-only">Not selectable</span>
            </td>
          ))}
        {columns.map((col) => (
          <td
            key={col.key}
            className={`${cellPad} text-sm ${alignClass[col.align ?? 'left']} ${
              col.className ?? ''
            }`}
            style={{ borderBottom: '1px solid var(--fd-line)' }}
          >
            {col.render
              ? col.render(row)
              : col.accessor
              ? col.accessor(row)
              : null}
          </td>
        ))}
      </tr>
    );
  };

  const renderGroupHeaderRow = (groupKey: string, groupRows: T[]) => (
    <tr key={`__group-${groupKey}`} className="bg-slate-800/40" data-testid="group-header">
      <td
        colSpan={totalCols}
        className={`${headPad} font-mono uppercase text-fd-mute`}
        style={{
          fontSize: '0.68rem',
          letterSpacing: '0.1em',
          borderTop: '1px solid var(--fd-line)',
          borderBottom: '1px solid var(--fd-line)',
        }}
      >
        {groupBy?.header
          ? groupBy.header(groupKey, groupRows)
          : defaultGroupHeader(groupKey, groupRows)}
      </td>
    </tr>
  );

  const renderBody = () =>
    groups ? (
      <tbody>
        {groups.map((g) => (
          <React.Fragment key={`group-${g.key}`}>
            {renderGroupHeaderRow(g.key, g.rows)}
            {g.rows.map((row) => renderRow(row))}
          </React.Fragment>
        ))}
      </tbody>
    ) : (
      <tbody>{visibleRows.map((row) => renderRow(row))}</tbody>
    );

  // ---- Pagination footer ----
  let footer: React.ReactNode = null;
  if (serverPagination) {
    const start = (serverPagination.page - 1) * serverPagination.pageSize + 1;
    const end = start + visibleRows.length - 1;
    footer = (
      <div className="flex items-center justify-between gap-3 px-3 py-2 border-t border-fd-line">
        <span className="text-xs text-fd-mute tabular-nums">
          {visibleRows.length === 0 ? '0 results' : `${start}–${end}`}
        </span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            className="p-1.5 rounded-sm border border-fd-line text-slate-300 disabled:opacity-40 disabled:cursor-not-allowed hover:bg-slate-700/40 transition-colors"
            disabled={serverPagination.loading || serverPagination.page <= 1}
            onClick={() => serverPagination.onPageChange(serverPagination.page - 1)}
            aria-label="Previous page"
          >
            <ChevronLeftIcon className="h-4 w-4" />
          </button>
          <button
            type="button"
            className="p-1.5 rounded-sm border border-fd-line text-slate-300 disabled:opacity-40 disabled:cursor-not-allowed hover:bg-slate-700/40 transition-colors"
            disabled={serverPagination.loading || !serverPagination.hasNext}
            onClick={() => serverPagination.onPageChange(serverPagination.page + 1)}
            aria-label="Next page"
          >
            <ChevronRightIcon className="h-4 w-4" />
          </button>
        </div>
      </div>
    );
  } else if (usingClientPagination && totalRows > 0) {
    const start = (safeClientPage - 1) * (pageSize as number) + 1;
    const end = Math.min(safeClientPage * (pageSize as number), totalRows);
    footer = (
      <div className="flex items-center justify-between gap-3 px-3 py-2 border-t border-fd-line">
        <span className="text-xs text-fd-mute tabular-nums">
          {start}&ndash;{end} of {totalRows}
        </span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            className="p-1.5 rounded-sm border border-fd-line text-slate-300 disabled:opacity-40 disabled:cursor-not-allowed hover:bg-slate-700/40 transition-colors"
            disabled={safeClientPage <= 1}
            onClick={() => setClientPage((p) => Math.max(1, p - 1))}
            aria-label="Previous page"
          >
            <ChevronLeftIcon className="h-4 w-4" />
          </button>
          <button
            type="button"
            className="p-1.5 rounded-sm border border-fd-line text-slate-300 disabled:opacity-40 disabled:cursor-not-allowed hover:bg-slate-700/40 transition-colors"
            disabled={safeClientPage >= totalPages}
            onClick={() => setClientPage((p) => Math.min(totalPages, p + 1))}
            aria-label="Next page"
          >
            <ChevronRightIcon className="h-4 w-4" />
          </button>
        </div>
      </div>
    );
  }

  // ---- Mobile cards (below md) ----
  const mobileView = mobileCards ? (
    <div className="md:hidden">
      {loading ? (
        <MobileDataList>
          {Array.from({ length: 3 }).map((_, i) => (
            <div
              key={i}
              className="bg-fd-panel rounded-sm border border-slate-700 p-4 animate-pulse"
            >
              <div className="h-5 bg-slate-700 rounded w-1/2 mb-3" />
              <div className="grid grid-cols-2 gap-3">
                <div className="h-4 bg-slate-700/50 rounded" />
                <div className="h-4 bg-slate-700/50 rounded" />
              </div>
            </div>
          ))}
        </MobileDataList>
      ) : isEmpty && empty ? (
        <EmptyState
          icon={empty.icon}
          title={empty.title}
          description={empty.description}
          action={empty.action}
        />
      ) : groups ? (
        <div className="space-y-4">
          {groups.map((g) => (
            <section key={`group-${g.key}`} aria-label={humanizeGroupKey(g.key)}>
              <div
                className="font-mono uppercase text-fd-mute mb-2 pb-1 border-b border-fd-line"
                style={{ fontSize: '0.68rem', letterSpacing: '0.1em' }}
                data-testid="group-header-mobile"
              >
                {groupBy?.header
                  ? groupBy.header(g.key, g.rows)
                  : defaultGroupHeader(g.key, g.rows)}
              </div>
              <MobileDataList>
                {g.rows.map((row) => (
                  <React.Fragment key={rowKey(row)}>{mobileCards(row)}</React.Fragment>
                ))}
              </MobileDataList>
            </section>
          ))}
        </div>
      ) : (
        <MobileDataList>
          {visibleRows.map((row) => (
            <React.Fragment key={rowKey(row)}>{mobileCards(row)}</React.Fragment>
          ))}
        </MobileDataList>
      )}
      {!isEmpty && footer}
    </div>
  ) : null;

  return (
    <div className={className}>
      {toolbar}

      {/* Desktop / default table view */}
      <div className={mobileCards ? 'hidden md:block' : ''}>
        {isEmpty && empty ? (
          <EmptyState
            icon={empty.icon}
            title={empty.title}
            description={empty.description}
            action={empty.action}
          />
        ) : (
          <div className="table-container border-fd-line">
            <div className={stickyHeader ? 'max-h-[70vh] overflow-y-auto' : 'overflow-x-auto'}>
              <table className={`table w-full ${fixedLayout ? 'table-fixed' : ''}`} data-testid="data-table">
                {renderHeader()}
                {loading ? renderLoadingRows() : renderBody()}
              </table>
            </div>
            {!loading && footer}
          </div>
        )}
      </div>

      {mobileView}
    </div>
  );
}

export default DataTable;
