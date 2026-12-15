/**
 * Left filter rail of the Parts & Assemblies list: Show, Type, Status, Flags,
 * Group by, and the saved views (server workspace views + filters saved on this
 * device). Purely presentational — the page owns the filter state and the counts.
 */
import React, { useId } from 'react';
import { BookmarkIcon, TrashIcon } from '@heroicons/react/24/outline';
import { Part } from '../../types';
import { TableWorkspace } from '../../hooks/useTableWorkspace';
import { TableWorkspaceControls } from '../ui/TableWorkspaceControls';
import {
  DevicePartFilter,
  PART_FLAG_OPTIONS,
  PART_STATUS_OPTIONS,
  PART_TYPE_FACET_OPTIONS,
  PartFacetCounts,
  PartFlag,
  PartsGroupBy,
  PartsListFilters,
  PartsShow,
} from './partsListModel';

interface PartsFilterRailProps {
  id?: string;
  className?: string;
  filters: PartsListFilters;
  onChange: (next: PartsListFilters) => void;
  counts: PartFacetCounts;
  /** Loaded parts that sit on an active BOM. */
  componentCount: number;
  workspace: TableWorkspace<Part>;
  deviceFilters: DevicePartFilter[];
  onSaveOnDevice: () => void;
  onApplyDeviceFilter: (filter: DevicePartFilter) => void;
  onImportDeviceFilter: (filter: DevicePartFilter) => void;
  onDeleteDeviceFilter: (filterId: string) => void;
  /** Off on the one-customer screen, where grouping by customer has nothing to group. */
  showGroupBy?: boolean;
}

const legendClass = 'mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-fd-mute';
const optionClass = 'flex items-center gap-2 py-0.5 text-sm text-fd-body-2';
const countClass = 'ml-auto tabular-nums text-xs text-fd-mute';

function toggle<T>(values: T[], value: T): T[] {
  return values.includes(value) ? values.filter(item => item !== value) : [...values, value];
}

export function PartsFilterRail({
  id,
  className = '',
  filters,
  onChange,
  counts,
  componentCount,
  workspace,
  deviceFilters,
  onSaveOnDevice,
  onApplyDeviceFilter,
  onImportDeviceFilter,
  onDeleteDeviceFilter,
  showGroupBy = true,
}: PartsFilterRailProps) {
  const name = useId();
  const set = (patch: Partial<PartsListFilters>) => onChange({ ...filters, ...patch });
  const importLocked = workspace.busy || workspace.loading || !workspace.enabled;

  return (
    <aside
      id={id}
      aria-label="Part filters"
      className={`space-y-4 self-start border border-fd-line bg-fd-panel p-3 ${className}`}
    >
      <fieldset>
        <legend className={legendClass}>Show</legend>
        {(
          [
            { value: 'top', label: 'Top level only' },
            { value: 'all', label: 'Every part' },
          ] as { value: PartsShow; label: string }[]
        ).map(option => (
          <label key={option.value} className={optionClass}>
            <input
              type="radio"
              name={`${name}-show`}
              value={option.value}
              checked={filters.show === option.value}
              onChange={() => set({ show: option.value })}
            />
            {option.label}
          </label>
        ))}
        {componentCount > 0 && (
          <p className="mt-1 text-xs text-fd-mute tabular-nums">
            {componentCount} component{componentCount === 1 ? '' : 's'}{' '}
            {filters.show === 'top' ? 'shown under their assemblies' : 'also listed on their own'}
          </p>
        )}
      </fieldset>

      <fieldset>
        <legend className={legendClass}>Type</legend>
        {PART_TYPE_FACET_OPTIONS.map(option => (
          <label key={option.value} className={optionClass}>
            <input
              type="checkbox"
              checked={filters.types.includes(option.value)}
              onChange={() => set({ types: toggle(filters.types, option.value) })}
            />
            {option.label}
            <span className={countClass}>{counts.types[option.value] ?? 0}</span>
          </label>
        ))}
      </fieldset>

      <fieldset>
        <legend className={legendClass}>Status</legend>
        {PART_STATUS_OPTIONS.map(option => (
          <label key={option.value} className={optionClass}>
            <input
              type="checkbox"
              checked={filters.statuses.includes(option.value)}
              onChange={() => set({ statuses: toggle(filters.statuses, option.value) })}
            />
            {option.label}
            <span className={countClass}>{counts.statuses[option.value] ?? 0}</span>
          </label>
        ))}
      </fieldset>

      <fieldset>
        <legend className={legendClass}>Flags</legend>
        {PART_FLAG_OPTIONS.map(option => (
          <label key={option.value} className={optionClass}>
            <input
              type="checkbox"
              checked={filters.flags.includes(option.value)}
              onChange={() => set({ flags: toggle<PartFlag>(filters.flags, option.value) })}
            />
            {option.label}
            <span className={countClass}>{counts.flags[option.value]}</span>
          </label>
        ))}
      </fieldset>

      {showGroupBy && (
        <fieldset>
          <legend className={legendClass}>Group by</legend>
          {(
            [
              { value: 'none', label: 'None' },
              { value: 'customer', label: 'Customer' },
            ] as { value: PartsGroupBy; label: string }[]
          ).map(option => (
            <label key={option.value} className={optionClass}>
              <input
                type="radio"
                name={`${name}-group`}
                value={option.value}
                checked={filters.groupBy === option.value}
                onChange={() => set({ groupBy: option.value })}
              />
              {option.label}
            </label>
          ))}
        </fieldset>
      )}

      <fieldset className="border-t border-fd-line pt-3">
        <legend className={`${legendClass} float-left w-full`}>Saved views</legend>
        <div className="clear-left">
          <TableWorkspaceControls workspace={workspace} tableOptions={false} className="" />
          <div className="mt-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-fd-mute">On this device</span>
              <button
                type="button"
                onClick={onSaveOnDevice}
                className="inline-flex items-center gap-1 text-xs text-fd-link hover:underline"
              >
                <BookmarkIcon className="h-3.5 w-3.5" aria-hidden="true" />
                Save on device
              </button>
            </div>
            {deviceFilters.length > 0 && (
              <ul className="mt-1.5 space-y-1">
                {deviceFilters.map(filter => (
                  <li key={filter.id} className="border border-fd-line bg-fd-sunken px-2 py-1 text-sm">
                    <div className="flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => onApplyDeviceFilter(filter)}
                        className="min-w-0 flex-1 truncate text-left text-fd-body-2 hover:text-white"
                        title={`Apply ${filter.name}`}
                      >
                        {filter.name}
                      </button>
                      <button
                        type="button"
                        onClick={() => onDeleteDeviceFilter(filter.id)}
                        className="p-0.5 text-fd-mute hover:text-red-300"
                        aria-label={`Delete ${filter.name}`}
                        title={`Delete ${filter.name}`}
                      >
                        <TrashIcon className="h-3.5 w-3.5" aria-hidden="true" />
                      </button>
                    </div>
                    <button
                      type="button"
                      className="text-xs text-fd-link hover:underline disabled:text-fd-faint disabled:no-underline"
                      disabled={importLocked}
                      aria-label={`Import ${filter.name} into my private views`}
                      onClick={() => onImportDeviceFilter(filter)}
                    >
                      Import to my account
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </fieldset>
    </aside>
  );
}

export default PartsFilterRail;
