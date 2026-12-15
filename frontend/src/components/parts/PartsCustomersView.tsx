/**
 * The Parts & Assemblies default landing: one card (or list row) per customer with
 * its part count, type mix and what needs attention. Purely presentational — the
 * page computes the summaries (`summarizeCustomers`) and owns search, sort and the
 * Cards/List layout; each customer is a real link to `/parts?customer=<name>`.
 */
import React from 'react';
import { Link } from 'react-router-dom';
import { ChevronRightIcon, UserGroupIcon } from '@heroicons/react/24/outline';
import { PartType } from '../../types';
import { partTypeColors } from '../../types/engineering';
import { partTypeLabel } from '../../utils/catalogGroups';
import { EmptyState } from '../ui/EmptyState';
import { CustomerSummary, customerParamOf, describeCustomerAttention } from './partsListModel';

export type CustomerLayout = 'cards' | 'list';

interface PartsCustomersViewProps {
  summaries: CustomerSummary[];
  layout: CustomerLayout;
  /** The search text the summaries were filtered by (for the empty state). */
  search: string;
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`;

/** Assembly first, then Manufactured, then any other class the customer's parts carry. */
const TYPE_ORDER: PartType[] = ['assembly', 'manufactured'];
function typeEntries(summary: CustomerSummary): [PartType, number][] {
  return (Object.entries(summary.types) as [PartType, number][])
    .filter(([, count]) => count > 0)
    .sort(([a], [b]) => {
      const rank = (type: PartType) => (TYPE_ORDER.includes(type) ? TYPE_ORDER.indexOf(type) : TYPE_ORDER.length);
      return rank(a) - rank(b) || a.localeCompare(b);
    });
}

export const customerHref = (summary: Pick<CustomerSummary, 'isNone' | 'label'>) =>
  `/parts?${new URLSearchParams({ customer: customerParamOf(summary) }).toString()}`;

const th = 'px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-wider text-fd-mute whitespace-nowrap';

export function PartsCustomersView({ summaries, layout, search }: PartsCustomersViewProps) {
  if (summaries.length === 0) {
    return search.trim() ? (
      <EmptyState
        icon={UserGroupIcon}
        title={`No customers match "${search.trim()}"`}
        description="Check the spelling, or search all parts instead."
      />
    ) : (
      <EmptyState icon={UserGroupIcon} title="No parts yet" description="Parts you create appear here by customer." />
    );
  }

  if (layout === 'list') {
    return (
      <div className="overflow-x-auto border border-fd-line bg-fd-panel">
        <table className="w-full min-w-[640px] divide-y divide-fd-line">
          <thead className="bg-fd-raised">
            <tr>
              <th className={th}>Customer</th>
              <th className={`${th} text-right`}>Parts</th>
              <th className={`${th} text-right`}>Assemblies</th>
              <th className={`${th} text-right`}>Not costed</th>
              <th className={`${th} text-right`}>Pending / obsolete</th>
              <th className="w-8 px-3 py-2">
                <span className="sr-only">Open</span>
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-fd-line">
            {summaries.map(summary => (
              <tr key={summary.key} className="hover:bg-slate-800/50">
                <td className="px-3 py-2 text-sm">
                  <Link
                    to={customerHref(summary)}
                    className={`font-medium hover:underline ${summary.isNone ? 'text-fd-mute' : 'text-fd-link'}`}
                  >
                    {summary.label}
                  </Link>
                </td>
                <td className="whitespace-nowrap px-3 py-2 text-right text-sm tabular-nums text-fd-ink">
                  {summary.total}
                </td>
                <td className="whitespace-nowrap px-3 py-2 text-right text-sm tabular-nums text-fd-body-2">
                  {summary.types.assembly || 0}
                </td>
                <td
                  className={`whitespace-nowrap px-3 py-2 text-right text-sm tabular-nums ${summary.uncosted ? 'text-amber-300' : 'text-fd-mute'}`}
                >
                  {summary.uncosted}
                </td>
                <td
                  className={`whitespace-nowrap px-3 py-2 text-right text-sm tabular-nums ${summary.pending + summary.obsolete ? 'text-amber-300' : 'text-fd-mute'}`}
                >
                  {summary.pending} / {summary.obsolete}
                </td>
                <td className="px-3 py-2 text-fd-mute">
                  <ChevronRightIcon className="h-4 w-4" aria-hidden="true" />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }

  return (
    <ul className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(280px,1fr))]">
      {summaries.map(summary => {
        const attention = describeCustomerAttention(summary);
        return (
          <li key={summary.key}>
            <Link
              to={customerHref(summary)}
              aria-label={`${summary.label}, ${plural(summary.total, 'part')}`}
              className="flex h-full flex-col gap-2 border border-fd-line bg-fd-panel p-3 hover:border-fd-line-bright hover:bg-fd-raised focus-visible:outline focus-visible:outline-2 focus-visible:outline-cyan-500"
            >
              <span
                className={`truncate text-sm font-semibold ${summary.isNone ? 'text-fd-mute' : 'text-fd-ink'}`}
                title={summary.label}
              >
                {summary.label}
              </span>
              <span className="flex items-baseline gap-1.5">
                <span className="text-3xl font-semibold tabular-nums text-white">{summary.total}</span>
                <span className="text-xs text-fd-mute">{summary.total === 1 ? 'part' : 'parts'}</span>
              </span>
              <span className="flex flex-wrap gap-1.5">
                {typeEntries(summary).map(([type, count]) => (
                  <span
                    key={type}
                    className={`inline-flex whitespace-nowrap rounded-sm px-1.5 py-0.5 text-xs font-medium ${partTypeColors[type] || ''}`}
                  >
                    {count} {partTypeLabel(type)}
                  </span>
                ))}
              </span>
              <span
                className={`mt-auto border-t border-fd-line pt-2 text-xs ${attention.needsAttention ? 'text-amber-300' : 'text-fd-mute'}`}
              >
                {attention.text}
              </span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

export default PartsCustomersView;
