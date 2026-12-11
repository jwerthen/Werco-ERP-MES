/**
 * Part Detail → Change Log (Unit Change Log PR 4a): the unit's engineering changes and floor
 * suggestions, read from `GET /parts/{id}/change-log`. Lazy — the page mounts it on first open.
 *
 * Filters live in the URL (`cl_rev`, `cl_item`, `cl_kind`, `cl_status`) so a reload, a shared link
 * or the Overview counts land on the same view. A row opens the entry by id through `?entry=`,
 * which the PAGE owns (so a deep link works from any tab).
 *
 * Record change (Admin / Manager / Engineering grant) and Suggest a change (any signed-in person)
 * are plain creates; the server gates and snapshots, and the list re-reads after each save.
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { DocumentMagnifyingGlassIcon } from '@heroicons/react/24/outline';
import { DataTable, StatusBadge, ComboBox, Button, type DataTableColumn } from '../ui';
import api from '../../services/api';
import type { Part, User } from '../../types';
import type { BOMItem } from '../../types/engineering';
import type { PartChangeEntry, PartChangeKind, PartChangeStatus } from '../../types/partChange';
import {
  ENGINEERING_CHANGE_STATUSES,
  FLOOR_SUGGESTION_STATUSES,
  OPEN_SUGGESTION_STATUSES,
  PART_CHANGE_KIND_LABELS,
  PART_CHANGE_SCOPE_LABELS,
  PART_CHANGE_STATUS_LABELS,
  UNVERIFIED_CHANGE_STATUSES,
  changeAuthorLabel,
  changeEntryTitle,
  changeItemLabel,
  formatChangeDate,
} from '../../utils/partChangeLabels';
import { canRecordPartChange, canSuggestPartChange } from '../../utils/recordWriteAccess';
import { RecordChangeDialog } from './changeLog/RecordChangeDialog';

interface PartChangeLogTabProps {
  part: Pick<Part, 'id' | 'part_number' | 'revision'>;
  bomItems: BOMItem[];
  user: User | null | undefined;
  /** Bumped by the page after a verb elsewhere (the entry modal), to re-read. */
  reloadKey?: number;
  onOpenEntry: (entryId: number) => void;
  /** After a create, so the page can refresh its counts. */
  onChanged?: () => void;
}

const ALL = 'all';
const LIST_LIMIT = 200; // the server cap (`le=200`)

/** Status filter presets: the two the Overview links to, then each status. */
const STATUS_PRESETS: Array<{ value: string; label: string }> = [
  { value: OPEN_SUGGESTION_STATUSES.join(','), label: 'Open suggestions' },
  { value: UNVERIFIED_CHANGE_STATUSES.join(','), label: 'Changes awaiting verification' },
];

/**
 * Item filter values: a BOM line's find # as-is, or — for a line with no find # — this prefix plus
 * its component part id. An entry linked to such a line stores no find #, so filtering it by the
 * line's item number would match nothing; the server filters it by component instead.
 */
const COMPONENT_ITEM_PREFIX = 'component:';

function itemFilterParams(value: string): { find_number?: string; component_part_id?: number } {
  if (!value) return {};
  if (value.startsWith(COMPONENT_ITEM_PREFIX)) {
    const id = Number(value.slice(COMPONENT_ITEM_PREFIX.length));
    return Number.isInteger(id) && id > 0 ? { component_part_id: id } : {};
  }
  return { find_number: value };
}

export function PartChangeLogTab({
  part,
  bomItems,
  user,
  reloadKey = 0,
  onOpenEntry,
  onChanged,
}: PartChangeLogTabProps) {
  const [searchParams, setSearchParams] = useSearchParams();
  const revisionFilter = searchParams.get('cl_rev') ?? part.revision;
  const itemFilter = searchParams.get('cl_item') ?? '';
  const kindFilter = (searchParams.get('cl_kind') ?? '') as '' | PartChangeKind;
  const statusFilter = searchParams.get('cl_status') ?? '';

  const [rows, setRows] = useState<PartChangeEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [revisions, setRevisions] = useState<string[]>([]);
  const [createKind, setCreateKind] = useState<PartChangeKind | null>(null);

  const setFilter = useCallback(
    (key: string, value: string | null) => {
      const next = new URLSearchParams(searchParams);
      if (value === null) next.delete(key);
      else next.set(key, value);
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams]
  );

  useEffect(() => {
    let cancelled = false;
    api
      .getPartRevisions(part.id)
      .then(history => {
        if (cancelled) return;
        const seen = new Set<string>();
        history.forEach(row => {
          if (row.revision) seen.add(row.revision);
          if (row.previous_revision) seen.add(row.previous_revision);
        });
        setRevisions(Array.from(seen));
      })
      .catch(() => {
        if (!cancelled) setRevisions([]);
      });
    return () => {
      cancelled = true;
    };
  }, [part.id, reloadKey]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(false);
    api
      .getPartChangeLog(part.id, {
        revision: revisionFilter === ALL ? undefined : revisionFilter,
        find_number: undefined,
        ...itemFilterParams(itemFilter),
        kind: kindFilter || undefined,
        status: statusFilter ? (statusFilter.split(',') as PartChangeStatus[]) : undefined,
        limit: LIST_LIMIT,
      })
      .then(result => {
        if (cancelled) return;
        setRows(result.items);
        setTotal(result.total);
      })
      .catch(() => {
        if (!cancelled) setError(true);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [part.id, revisionFilter, itemFilter, kindFilter, statusFilter, reloadKey, attempt]);

  const revisionOptions = useMemo(() => {
    const values = new Set<string>([part.revision, ...revisions]);
    if (revisionFilter !== ALL) values.add(revisionFilter);
    return Array.from(values).sort();
  }, [part.revision, revisions, revisionFilter]);

  const itemOptions = useMemo(() => {
    const seen = new Set<string>();
    return [...bomItems]
      .sort((a, b) => a.item_number - b.item_number)
      .map(item => ({
        item,
        value: item.find_number || `${COMPONENT_ITEM_PREFIX}${item.component_part_id}`,
      }))
      .filter(({ value }) => {
        if (seen.has(value)) return false;
        seen.add(value);
        return true;
      })
      .map(({ item, value }) => ({
        value,
        label: `${item.find_number || item.item_number} — ${item.component_part?.part_number ?? ''}`,
        group: item.splice_group ? `Splice ${item.splice_group}` : undefined,
      }));
  }, [bomItems]);

  const columns: Array<DataTableColumn<PartChangeEntry>> = useMemo(
    () => [
      {
        key: 'label',
        header: 'Entry',
        accessor: row => row.id,
        sortable: true,
        render: row => <span className="tabular-nums text-slate-300">{row.label}</span>,
        csv: row => row.label,
      },
      {
        key: 'item',
        header: 'Item',
        accessor: row => row.find_number ?? '',
        sortable: true,
        render: row => <span className="tabular-nums">{changeItemLabel(row)}</span>,
        csv: row => changeItemLabel(row),
      },
      {
        key: 'kind',
        header: 'Kind',
        accessor: row => row.kind,
        sortable: true,
        render: row => PART_CHANGE_KIND_LABELS[row.kind],
        csv: row => PART_CHANGE_KIND_LABELS[row.kind],
      },
      {
        key: 'title',
        header: 'Summary',
        accessor: row => changeEntryTitle(row),
        render: row => <span className="[overflow-wrap:anywhere]">{changeEntryTitle(row)}</span>,
      },
      {
        key: 'status',
        header: 'Status',
        accessor: row => row.status,
        sortable: true,
        render: row => <StatusBadge status={row.status} />,
        csv: row => PART_CHANGE_STATUS_LABELS[row.status] ?? row.status,
      },
      {
        key: 'scope',
        header: 'Applies to',
        accessor: row => row.scope,
        render: row =>
          row.scope === 'this_unit_only' ? `Unit ${row.unit_number ?? '—'}` : PART_CHANGE_SCOPE_LABELS[row.scope],
        csv: row =>
          row.scope === 'this_unit_only' ? `Unit ${row.unit_number ?? ''}` : PART_CHANGE_SCOPE_LABELS[row.scope],
      },
      {
        key: 'author',
        header: 'Recorded by',
        accessor: row => changeAuthorLabel(row),
        sortable: true,
      },
      {
        key: 'date',
        header: 'Date',
        accessor: row => row.occurred_on,
        sortable: true,
        render: row => <span className="tabular-nums">{formatChangeDate(row.occurred_on)}</span>,
        csv: row => row.occurred_on,
      },
      {
        key: 'verified',
        header: 'Verified on',
        accessor: row => row.verified_work_order_number ?? '',
        render: row =>
          row.verified_by ? (
            <span className="tabular-nums">
              {[row.verified_work_order_number, row.verified_unit_number ? `unit ${row.verified_unit_number}` : '']
                .filter(Boolean)
                .join(' · ') || 'Verified'}
            </span>
          ) : (
            <span className="text-slate-500">—</span>
          ),
      },
    ],
    []
  );

  const filtersActive = revisionFilter !== part.revision || !!itemFilter || !!kindFilter || !!statusFilter;

  const toolbar = (
    <div className="flex flex-wrap items-end gap-2">
      <div>
        <label htmlFor="cl-filter-rev" className="block text-[11px] uppercase tracking-wide text-slate-500">
          Revision
        </label>
        <select
          id="cl-filter-rev"
          className="input input-sm"
          value={revisionFilter}
          onChange={e => setFilter('cl_rev', e.target.value === part.revision ? null : e.target.value)}
        >
          {revisionOptions.map(rev => (
            <option key={rev} value={rev}>
              Rev {rev}
              {rev === part.revision ? ' (current)' : ''}
            </option>
          ))}
          <option value={ALL}>All revisions</option>
        </select>
      </div>
      <div className="w-56">
        <label htmlFor="cl-filter-item" className="block text-[11px] uppercase tracking-wide text-slate-500">
          Item
        </label>
        <ComboBox
          id="cl-filter-item"
          options={itemOptions}
          value={itemFilter}
          onChange={value => setFilter('cl_item', value || null)}
          emptyOptionLabel="All items"
          placeholder="Find #…"
          noResultsLabel="No BOM line matches"
        />
      </div>
      <div>
        <label htmlFor="cl-filter-kind" className="block text-[11px] uppercase tracking-wide text-slate-500">
          Kind
        </label>
        <select
          id="cl-filter-kind"
          className="input input-sm"
          value={kindFilter}
          onChange={e => setFilter('cl_kind', e.target.value || null)}
        >
          <option value="">All kinds</option>
          <option value="engineering_change">Engineering changes</option>
          <option value="floor_suggestion">Floor suggestions</option>
        </select>
      </div>
      <div>
        <label htmlFor="cl-filter-status" className="block text-[11px] uppercase tracking-wide text-slate-500">
          Status
        </label>
        <select
          id="cl-filter-status"
          className="input input-sm"
          value={statusFilter}
          onChange={e => setFilter('cl_status', e.target.value || null)}
        >
          <option value="">All statuses</option>
          {STATUS_PRESETS.map(preset => (
            <option key={preset.value} value={preset.value}>
              {preset.label}
            </option>
          ))}
          <optgroup label="Engineering change">
            {ENGINEERING_CHANGE_STATUSES.map(status => (
              <option key={status} value={status}>
                {PART_CHANGE_STATUS_LABELS[status]}
              </option>
            ))}
          </optgroup>
          <optgroup label="Floor suggestion">
            {FLOOR_SUGGESTION_STATUSES.map(status => (
              <option key={status} value={status}>
                {PART_CHANGE_STATUS_LABELS[status]}
              </option>
            ))}
          </optgroup>
        </select>
      </div>
      {filtersActive && (
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            const next = new URLSearchParams(searchParams);
            ['cl_rev', 'cl_item', 'cl_kind', 'cl_status'].forEach(key => next.delete(key));
            setSearchParams(next, { replace: true });
          }}
        >
          Clear filters
        </Button>
      )}
      <div className="ml-auto flex gap-2">
        {canSuggestPartChange(user) && (
          <Button size="sm" variant="secondary" onClick={() => setCreateKind('floor_suggestion')}>
            Suggest a change
          </Button>
        )}
        {canRecordPartChange(user) && (
          <Button size="sm" onClick={() => setCreateKind('engineering_change')}>
            Record change
          </Button>
        )}
      </div>
    </div>
  );

  return (
    <section aria-labelledby="part-change-log-title" className="space-y-2">
      <h2 id="part-change-log-title" className="sr-only">
        Change log
      </h2>
      <DataTable
        columns={columns}
        data={rows}
        rowKey={row => row.id}
        onRowClick={row => onOpenEntry(row.id)}
        loading={loading}
        error={error ? 'Unable to load the change log.' : false}
        onRetry={() => setAttempt(n => n + 1)}
        defaultSort={{ key: 'label', dir: 'desc' }}
        pageSize={50}
        dense
        toolbarStart={toolbar}
        csvExport={{ filename: `${part.part_number}-change-log.csv` }}
        empty={{
          icon: DocumentMagnifyingGlassIcon,
          title: filtersActive ? 'No entries match these filters' : 'No changes recorded for this part',
          description: filtersActive
            ? 'Try All revisions, or clear the filters.'
            : 'Engineering changes and floor suggestions for this unit are listed here.',
        }}
      />
      {total > rows.length && (
        <p className="text-xs text-slate-500">
          Showing the first {rows.length} of {total} entries. Narrow the filters to see the rest.
        </p>
      )}
      <RecordChangeDialog
        open={createKind !== null}
        kind={createKind ?? 'engineering_change'}
        part={part}
        bomItems={bomItems}
        onClose={() => setCreateKind(null)}
        onSaved={saved => {
          setCreateKind(null);
          setAttempt(n => n + 1);
          onChanged?.();
          onOpenEntry(saved.id);
        }}
      />
    </section>
  );
}

export default PartChangeLogTab;
