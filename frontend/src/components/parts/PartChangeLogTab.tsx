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
 *
 * PR 4d: Export sheet (Admin / Manager / Quality / Engineering grant) downloads the audited XLSX in
 * the legacy workbook's layout; Import workbook (Admin / Manager only, owner decision Q1) opens the
 * preview-then-commit importer for the legacy workbook.
 *
 * PR 7b: the re-confirmation checklist (ReconfirmChecklist) sits above the table when a new
 * customer revision has flagged changes from an earlier revision.
 *
 * PR 10a: the read always includes the entries recorded on an assembly that name this part as the
 * changed component (owner decision Q9), and — when the part is in a same-as group and the
 * "Include same-as parts" toggle (`?same_as=1`) is on — every member's entries, each sibling row
 * chipped "from <part>". The scope comes from `changeLogScopeParams`, which the page's status-count
 * read uses too, so the Overview counters and this tab never disagree.
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { ArrowDownTrayIcon, ArrowUpTrayIcon, DocumentMagnifyingGlassIcon } from '@heroicons/react/24/outline';
import { DataTable, StatusBadge, ComboBox, Button, LoadingButton, useToast, type DataTableColumn } from '../ui';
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
  changeEntryLabel,
  changeEntryTitle,
  changeItemLabel,
  formatChangeDate,
} from '../../utils/partChangeLabels';
import {
  canExportPartChangeLog,
  canImportPartChangeLog,
  canRecordPartChange,
  canSuggestPartChange,
} from '../../utils/recordWriteAccess';
import { toDisplayString } from '../../utils/apiError';
import { saveImportDownload } from '../imports/RecoverableImport';
import { RecordChangeDialog } from './changeLog/RecordChangeDialog';
import { ChangeLogImportDialog } from './changeLog/ChangeLogImportDialog';
import { ReconfirmChecklist } from './changeLog/ReconfirmChecklist';
import { CarriedChip, SameAsToggle, SiblingChip, useSameAsFlag } from './sameAs/SameAsControls';
import { changeLogScopeParams, siblingLabel } from '../../utils/partSameAs';

interface PartChangeLogTabProps {
  part: Pick<Part, 'id' | 'part_number' | 'revision'> & Partial<Pick<Part, 'customer_id'>>;
  bomItems: BOMItem[];
  user: User | null | undefined;
  /** Bumped by the page after a verb elsewhere (the entry modal), to re-read. */
  reloadKey?: number;
  onOpenEntry: (entryId: number) => void;
  /**
   * The entry a deep link (`?entry=`) named, or the one last opened: its row is highlighted
   * so closing the modal leaves the reader on that line.
   */
  highlightEntryId?: number;
  /** After a create, so the page can refresh its counts. */
  onChanged?: () => void;
  /**
   * PR 7b: the part-wide `needs_reconfirmation` count (the page's status counts, every revision).
   * Above zero, the re-confirmation checklist banner shows.
   */
  reconfirmCount?: number;
  /** PR 10a: how many other parts share this part's same-as group (0 hides the toggle). */
  sameAsSiblingCount?: number;
}

const ALL = 'all';
/** The deep-linked / last-opened entry's row: a navy wash and a hairline accent, no shadow. */
export const HIGHLIGHT_ROW_CLASS =
  'part-change-row-highlight bg-werco-navy-500/20 outline outline-1 -outline-offset-1 outline-werco-navy-400/60';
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
  highlightEntryId,
  onChanged,
  reconfirmCount = 0,
  sameAsSiblingCount = 0,
}: PartChangeLogTabProps) {
  const [searchParams, setSearchParams] = useSearchParams();
  const sameAs = useSameAsFlag(sameAsSiblingCount);
  const includeSameAs = sameAs.effective;
  // With same-as on, the default is ALL revisions: each sibling's rows carry its OWN revision, so
  // filtering them by this part's revision would hide a sibling at another revision.
  const defaultRevision = includeSameAs ? ALL : part.revision;
  const revisionFilter = searchParams.get('cl_rev') ?? defaultRevision;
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
  const [importOpen, setImportOpen] = useState(false);
  const [exporting, setExporting] = useState(false);
  const { showToast } = useToast();

  // The workbook-layout XLSX for the revision on screen (every revision when "All" is chosen).
  // Audited server-side; a refusal (403 for a read-only token, 404) is shown verbatim.
  const exportWorkbook = async () => {
    if (exporting) return;
    setExporting(true);
    try {
      const { blob, filename } = await api.exportPartChangeLog(part.id, {
        revision: revisionFilter === ALL ? undefined : revisionFilter,
      });
      saveImportDownload(blob, filename);
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      showToast('error', toDisplayString(detail) || 'The change log could not be exported.');
    } finally {
      setExporting(false);
    }
  };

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
        ...changeLogScopeParams(includeSameAs),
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
  }, [part.id, revisionFilter, itemFilter, kindFilter, statusFilter, includeSameAs, reloadKey, attempt]);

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
        render: row => {
          const sibling = siblingLabel(row, part.id);
          return (
            <span className="block">
              <span className="tabular-nums text-slate-300">{row.label}</span>
              {sibling && (
                <span className="block">
                  <SiblingChip partNumber={sibling} />
                </span>
              )}
              {row.carried_from_entry_id && (
                <span className="block">
                  <CarriedChip label={row.carried_from_label ?? changeEntryLabel(row.carried_from_entry_id)} />
                </span>
              )}
            </span>
          );
        },
        csv: row => {
          const sibling = siblingLabel(row, part.id);
          const carried = row.carried_from_entry_id
            ? ` (carried from ${row.carried_from_label ?? changeEntryLabel(row.carried_from_entry_id)})`
            : '';
          return (sibling ? `${row.label} (from ${sibling})` : row.label) + carried;
        },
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
    [part.id]
  );

  const filtersActive = revisionFilter !== defaultRevision || !!itemFilter || !!kindFilter || !!statusFilter;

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
          onChange={e => setFilter('cl_rev', e.target.value === defaultRevision ? null : e.target.value)}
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
      <SameAsToggle siblingCount={sameAsSiblingCount} checked={sameAs.flag} onChange={sameAs.setFlag} />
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
        {canExportPartChangeLog(user) && (
          <LoadingButton
            size="sm"
            variant="ghost"
            onClick={() => void exportWorkbook()}
            loading={exporting}
            loadingText="Exporting…"
            className="inline-flex items-center"
          >
            <ArrowDownTrayIcon className="mr-1 h-4 w-4" aria-hidden="true" />
            Export sheet
          </LoadingButton>
        )}
        {canImportPartChangeLog(user) && (
          <Button size="sm" variant="ghost" onClick={() => setImportOpen(true)} className="inline-flex items-center">
            <ArrowUpTrayIcon className="mr-1 h-4 w-4" aria-hidden="true" />
            Import workbook
          </Button>
        )}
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
      <ReconfirmChecklist
        part={part}
        count={reconfirmCount}
        user={user}
        reloadKey={reloadKey + attempt}
        onOpenEntry={onOpenEntry}
        onChanged={() => {
          setAttempt(n => n + 1);
          onChanged?.();
        }}
      />
      <DataTable
        columns={columns}
        data={rows}
        rowKey={row => row.id}
        onRowClick={row => onOpenEntry(row.id)}
        rowClassName={row => (highlightEntryId && row.id === highlightEntryId ? HIGHLIGHT_ROW_CLASS : '')}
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
      {canImportPartChangeLog(user) && (
        <ChangeLogImportDialog
          open={importOpen}
          defaultCustomerId={part.customer_id ?? null}
          onClose={() => setImportOpen(false)}
          onCommitted={() => {
            setAttempt(n => n + 1);
            onChanged?.();
          }}
        />
      )}
    </section>
  );
}

export default PartChangeLogTab;
