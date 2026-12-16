/**
 * Today's output — the wallboard's plant-wide `today` block (the current production day) as
 * linked stats, plus the latest operation completions from the heartbeat with the machine
 * each ran on.
 *
 * There is no per-machine output total in any existing payload (the heartbeat carries the
 * ten newest completions only, and the wallboard's totals are plant-wide), so this panel does
 * not draw per-machine output bars or a plan line — it never derives a total from a capped list.
 */
import React from 'react';
import { ClockIcon } from '@heroicons/react/24/outline';
import { CockpitPanel } from '../../cockpit';
import { EmptyState } from '../../ui';
import type { DashboardData } from '../../../types';
import type { WallboardResponse } from '../../../types/wallboard';
import { formatCentralTime } from '../../../utils/centralTime';
import { sourceData, useSectionSource } from '../DashboardWidgetContext';
import {
  ForbiddenNotice,
  PanelAction,
  PanelStat,
  SourceBody,
  WidgetLink,
  WO_LINK_CLASS,
  WO_TEXT_CLASS,
  isStale,
  workOrderSearchHref,
} from '../shared';

export const OUTPUT_HREFS = {
  panel: '/analytics/production',
  operations: '/analytics/production',
  pieces: '/analytics/production',
  workOrders: '/work-orders?status=complete&cots=1',
  onClock: '/shop-floor',
  hours: '/labor-review',
  receipts: '/receiving',
  scrap: '/analytics/quality',
} as const;

function formatQuantity(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(2).replace(/\.?0+$/, '');
}

function RecentCompletions({ completions }: { completions: DashboardData['recent_completions'] }) {
  if (completions.length === 0) return null;
  return (
    <div>
      <h3 className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-slate-400">Latest completions</h3>
      <ul className="divide-y divide-fd-line">
        {completions.slice(0, 6).map((completion, index) => (
          <li
            key={`${completion.work_order_number ?? 'wo'}-${completion.completed_at ?? index}`}
            className="flex items-center gap-2 py-1 text-[11px]"
          >
            {completion.work_order_number ? (
              <WidgetLink
                href={workOrderSearchHref(completion.work_order_number)}
                className={WO_LINK_CLASS}
                textClassName={WO_TEXT_CLASS}
              >
                {completion.work_order_number}
              </WidgetLink>
            ) : (
              <span className={WO_TEXT_CLASS}>—</span>
            )}
            <span className="min-w-0 flex-1 truncate text-slate-400">
              {[completion.operation_name, completion.work_center_name].filter(Boolean).join(' · ')}
            </span>
            <span className="flex-shrink-0 tabular-nums text-slate-300">
              {formatQuantity(completion.quantity_complete)} pcs
            </span>
            <span className="w-14 flex-shrink-0 text-right tabular-nums text-slate-500">
              {completion.completed_at ? formatCentralTime(completion.completed_at) : '—'}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function TodaysOutputPanel({ data }: { data: DashboardData }) {
  const source = useSectionSource<WallboardResponse>('wallboard');
  const wallboard = sourceData(source);
  return (
    <CockpitPanel
      title="Today's output"
      subtitle={isStale(source.state) ? 'Last verified · refresh failed' : 'This production day, plant-wide'}
      headerExtra={
        <PanelAction href={OUTPUT_HREFS.panel} label="Production analytics" ariaLabel="Open production analytics" />
      }
    >
      <div className="space-y-3">
        {source.notAvailable ? (
          <ForbiddenNotice />
        ) : (
          <SourceBody
            state={source.state}
            loadingText="Loading today's output…"
            errorTitle="Today's output is unavailable"
          >
            {() => {
              const today = wallboard?.today;
              if (!today) {
                return (
                  <EmptyState
                    icon={ClockIcon}
                    title="Today's totals are unavailable"
                    description="The shop could not total today's work. They return on the next refresh."
                  />
                );
              }
              return (
                <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
                  <PanelStat label="Operations done" value={today.ops_completed} href={OUTPUT_HREFS.operations} />
                  <PanelStat
                    label="Pieces done"
                    value={formatQuantity(today.pieces_completed)}
                    href={OUTPUT_HREFS.pieces}
                  />
                  <PanelStat label="WOs completed" value={today.wos_completed} href={OUTPUT_HREFS.workOrders} />
                  <PanelStat
                    label="On the clock"
                    value={today.operators_on_clock}
                    hint="Operators"
                    href={OUTPUT_HREFS.onClock}
                  />
                  <PanelStat
                    label="Hours logged"
                    value={today.hours_logged == null ? '—' : `${today.hours_logged.toFixed(1)}h`}
                    href={OUTPUT_HREFS.hours}
                  />
                  <PanelStat label="Receipts" value={today.receipts} href={OUTPUT_HREFS.receipts} />
                  <PanelStat
                    label="Scrap events"
                    value={today.scrap_events}
                    valueClassName={today.scrap_events > 0 ? 'text-amber-400' : 'text-white'}
                    href={OUTPUT_HREFS.scrap}
                  />
                </div>
              );
            }}
          </SourceBody>
        )}
        <RecentCompletions completions={data.recent_completions || []} />
      </div>
    </CockpitPanel>
  );
}
