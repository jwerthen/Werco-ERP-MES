/**
 * The Parts & Assemblies table: top-level part rows, optional customer sections,
 * and assemblies that expand in place to their BOM components (indented under a
 * tree guide line, with the BOM quantity). Row click opens the part; the part
 * number is also a real link, so the row is reachable by keyboard.
 */
import React, { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDownIcon, ChevronRightIcon } from '@heroicons/react/24/outline';
import { Part, PartType } from '../../types';
import { partTypeColors } from '../../types/engineering';
import { StatusBadge } from '../ui/StatusBadge';
import { EmptyState } from '../ui/EmptyState';
import { groupPartsByCustomer, isUncosted, PartGroup, PartsGroupBy } from './partsListModel';

export interface BOMComponentPart {
  id: number;
  part_number: string;
  name: string;
  revision: string;
  part_type: PartType;
}

export interface BOMItemSummary {
  id: number;
  component_part_id: number;
  quantity: number;
  item_number: number;
  component_part?: BOMComponentPart;
}

interface PartsTreeTableProps {
  rows: Part[];
  groupBy: PartsGroupBy;
  bomData: Record<number, BOMItemSummary[]>;
  getPartById: (partId: number) => Part | undefined;
  expandedParts: ReadonlySet<number>;
  onToggleExpanded: (partId: number) => void;
  selectedPartIds: ReadonlySet<number>;
  onToggleSelected: (partId: number) => void;
  allVisibleSelected: boolean;
  onToggleAllVisible: () => void;
  /** Customer-group keys the user has collapsed. Owned by the page so select-all can skip them. */
  collapsedGroups: ReadonlySet<string>;
  onToggleGroup: (key: string) => void;
  onOpenPart: (partId: number) => void;
  /** Off on the one-customer screen, where every row would repeat the heading. */
  showCustomerColumn?: boolean;
}

const th = 'px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-wider text-fd-mute whitespace-nowrap';

function TypeTag({ type }: { type: PartType }) {
  return (
    <span
      className={`inline-flex whitespace-nowrap rounded-sm px-1.5 py-0.5 text-xs font-medium capitalize ${partTypeColors[type] || ''}`}
    >
      {type.replace(/_/g, ' ')}
    </span>
  );
}

function formatCost(part: Pick<Part, 'standard_cost'>) {
  return isUncosted(part) ? (
    <span className="text-fd-mute">Not costed</span>
  ) : (
    `$${Number(part.standard_cost).toFixed(2)}`
  );
}

export function PartsTreeTable({
  rows,
  groupBy,
  bomData,
  getPartById,
  expandedParts,
  onToggleExpanded,
  selectedPartIds,
  onToggleSelected,
  allVisibleSelected,
  onToggleAllVisible,
  collapsedGroups,
  onToggleGroup,
  onOpenPart,
  showCustomerColumn = true,
}: PartsTreeTableProps) {
  const columnCount = showCustomerColumn ? 6 : 5;
  const groups: PartGroup[] = useMemo(
    () => (groupBy === 'customer' ? groupPartsByCustomer(rows) : [{ key: 'all', label: '', parts: rows }]),
    [groupBy, rows]
  );

  const renderComponentRows = (part: Part, items: BOMItemSummary[]) =>
    items.map(item => {
      const full = getPartById(item.component_part_id);
      const component = full || item.component_part;
      return (
        <tr
          key={`${part.id}-${item.id}`}
          onClick={() => component && onOpenPart(component.id)}
          className="cursor-pointer bg-fd-sunken hover:bg-slate-800/50"
        >
          <td className="px-3 py-1.5" aria-label="Component row" />
          <td className="relative py-1.5 pl-12 pr-3">
            <span aria-hidden="true" className="absolute bottom-0 left-[1.4rem] top-0 border-l border-fd-line-bright" />
            <span aria-hidden="true" className="absolute left-[1.4rem] top-1/2 w-4 border-t border-fd-line-bright" />
            <div className="flex min-w-0 items-baseline gap-2">
              {component ? (
                <Link
                  to={`/parts/${component.id}`}
                  onClick={event => event.stopPropagation()}
                  className="font-mono text-sm text-fd-link hover:underline"
                >
                  {component.part_number}
                </Link>
              ) : (
                <span className="font-mono text-sm text-fd-mute">Part #{item.component_part_id}</span>
              )}
              {component?.revision && <span className="text-xs text-fd-mute">{component.revision}</span>}
              <span className="truncate text-sm text-fd-body">{component?.name || '-'}</span>
            </div>
          </td>
          {showCustomerColumn && (
            <td className="truncate px-3 py-1.5 text-sm text-fd-mute" title={full?.customer_name || undefined}>
              {full?.customer_name || '-'}
            </td>
          )}
          <td className="whitespace-nowrap px-3 py-1.5 text-right text-sm tabular-nums text-fd-body-2">
            × {item.quantity}
          </td>
          <td className="px-3 py-1.5">{component && <TypeTag type={component.part_type} />}</td>
          <td className="px-3 py-1.5">
            {full ? <StatusBadge status={full.status} /> : <span className="text-xs text-fd-mute">BOM item</span>}
          </td>
        </tr>
      );
    });

  const renderPartRow = (part: Part) => {
    const bomItems = bomData[part.id] || [];
    const isExpanded = expandedParts.has(part.id);
    return (
      <React.Fragment key={part.id}>
        <tr onClick={() => onOpenPart(part.id)} className="cursor-pointer hover:bg-slate-800/50">
          <td className="w-10 px-3 py-2" onClick={event => event.stopPropagation()}>
            <input
              type="checkbox"
              checked={selectedPartIds.has(part.id)}
              onChange={() => onToggleSelected(part.id)}
              className="rounded-sm border-slate-600 bg-slate-900 text-cyan-500"
              aria-label={`Select part ${part.part_number}`}
            />
          </td>
          <td className="px-3 py-2">
            <div className="flex min-w-0 items-center gap-2">
              <span className="inline-flex w-5 shrink-0 justify-center">
                {bomItems.length > 0 && (
                  <button
                    type="button"
                    onClick={event => {
                      event.stopPropagation();
                      onToggleExpanded(part.id);
                    }}
                    className="text-fd-mute hover:text-fd-ink"
                    aria-expanded={isExpanded}
                    aria-label={`${isExpanded ? 'Collapse' : 'Expand'} BOM for ${part.part_number}`}
                    title={isExpanded ? 'Collapse BOM' : 'Expand BOM'}
                  >
                    {isExpanded ? (
                      <ChevronDownIcon className="h-4 w-4" aria-hidden="true" />
                    ) : (
                      <ChevronRightIcon className="h-4 w-4" aria-hidden="true" />
                    )}
                  </button>
                )}
              </span>
              <Link
                to={`/parts/${part.id}`}
                onClick={event => event.stopPropagation()}
                className="whitespace-nowrap font-mono text-sm font-medium text-fd-link hover:underline"
              >
                {part.part_number}
              </Link>
              <span className="text-xs text-fd-mute">{part.revision}</span>
              <span className="min-w-0 truncate text-sm text-fd-body-2" title={part.name}>
                {part.name}
              </span>
              {part.is_critical && (
                <span className="shrink-0 rounded-sm bg-red-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-red-400">
                  CRIT
                </span>
              )}
              {bomItems.length > 0 && (
                <span className="shrink-0 whitespace-nowrap text-xs text-fd-mute tabular-nums">
                  {bomItems.length} part{bomItems.length === 1 ? '' : 's'}
                </span>
              )}
            </div>
            {part.customer_part_number && (
              <div className="pl-7 text-xs text-fd-mute">Cust P/N: {part.customer_part_number}</div>
            )}
          </td>
          {showCustomerColumn && (
            <td className="truncate px-3 py-2 text-sm text-fd-body" title={part.customer_name || undefined}>
              {part.customer_name || '-'}
            </td>
          )}
          <td className="whitespace-nowrap px-3 py-2 text-right text-sm tabular-nums">{formatCost(part)}</td>
          <td className="px-3 py-2">
            <TypeTag type={part.part_type} />
          </td>
          <td className="px-3 py-2">
            <StatusBadge status={part.status} />
          </td>
        </tr>
        {isExpanded && renderComponentRows(part, bomItems)}
      </React.Fragment>
    );
  };

  return (
    <div className="overflow-x-auto border border-fd-line bg-fd-panel">
      <table className="min-w-[760px] w-full table-fixed divide-y divide-fd-line">
        <thead className="bg-fd-raised">
          <tr>
            <th className="w-10 px-3 py-2">
              <input
                type="checkbox"
                checked={allVisibleSelected}
                onChange={onToggleAllVisible}
                className="rounded-sm border-slate-600 bg-slate-900 text-cyan-500"
                aria-label="Select all visible parts"
              />
            </th>
            <th className={th}>Part</th>
            {showCustomerColumn && <th className={`${th} w-[14%]`}>Customer</th>}
            <th className={`${th} w-24 text-right`}>Qty / cost</th>
            <th className={`${th} w-28`}>Type</th>
            <th className={`${th} w-24`}>Status</th>
          </tr>
        </thead>
        {groups.map(group => {
          // Collapse applies only to customer sections: the ungrouped view's synthetic group has no
          // header to re-expand it, and its key could clash with a customer's.
          const collapsed = groupBy === 'customer' && collapsedGroups.has(group.key);
          return (
            <tbody key={group.key} className="divide-y divide-fd-line">
              {groupBy === 'customer' && (
                <tr className="bg-fd-raised">
                  <th scope="colgroup" colSpan={columnCount} className="px-3 py-1.5 text-left">
                    <button
                      type="button"
                      onClick={() => onToggleGroup(group.key)}
                      aria-expanded={!collapsed}
                      className="inline-flex items-center gap-2 text-sm font-semibold text-fd-ink"
                    >
                      {collapsed ? (
                        <ChevronRightIcon className="h-4 w-4 text-fd-mute" aria-hidden="true" />
                      ) : (
                        <ChevronDownIcon className="h-4 w-4 text-fd-mute" aria-hidden="true" />
                      )}
                      {group.label}
                      <span className="text-xs font-normal text-fd-mute tabular-nums">
                        {group.parts.length} part{group.parts.length === 1 ? '' : 's'}
                      </span>
                    </button>
                  </th>
                </tr>
              )}
              {!collapsed && group.parts.map(renderPartRow)}
            </tbody>
          );
        })}
      </table>
      {rows.length === 0 && (
        <div className="p-4">
          <EmptyState title="No parts match these filters" description="Clear a filter or change the search." />
        </div>
      )}
    </div>
  );
}

export default PartsTreeTable;
