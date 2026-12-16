/**
 * The dashboard's two tile rows.
 *
 * EXCEPTIONS (the only colored tiles — red/amber when above zero, green when clear):
 *  - Overdue work orders: the heartbeat's `summary.overdue` (DUE date before Central today,
 *    COTS included), with the oldest one from the `workOrdersOverdue` source;
 *  - Blocked / on hold: the wallboard's open blockers (`blocked_total`, counted per BLOCKER)
 *    plus its work orders on hold (`quality.wos_on_hold`). The detail line splits the two;
 *  - Machines down: machines with an open downtime event (`downtime` source);
 *  - Open NCRs: `GET /quality/summary`, with open CARs for viewers who may open Quality.
 *
 * HEALTH (neutral): on-time delivery (30 days), due in the next 7 days (by promise date),
 * active work orders and operations completed today.
 *
 * Every tile links to the screen where you act on it (see each `href`); a destination the
 * viewer cannot open renders as plain text.
 */
import React from 'react';
import type { DashboardData } from '../../types';
import type { ActiveDowntimeEvent, KpiDashboardResponse, QualitySummaryData } from '../../types/dashboardWidgetData';
import type { WallboardResponse } from '../../types/wallboard';
import type { WorkOrderBrowseResponse } from '../../types/workOrderBrowse';
import type { WorkOrderDueDatesResponse } from '../../types/workOrderDueDates';
import { daysBetween } from '../dueDates/dueDateMath';
import { getCentralTodayISODate, toDate } from '../../utils/centralTime';
import { DashboardTile, exceptionTone } from './DashboardTile';
import { sourceData, useDashboardWidgetEnv, useSectionSource } from './DashboardWidgetContext';
import { formatDuration, humanize } from './shared';

export const TILE_HREFS = {
  overdue: '/work-orders?scope=overdue&cots=1',
  blocked: '/work-orders?status=on_hold&cots=1',
  machinesDown: '/downtime',
  openNcrs: '/quality?tab=ncr&filter=open',
  onTime: '/analytics',
  dueSoon: '/due-dates?view=board',
  activeWorkOrders: '/work-orders?status=in_progress&cots=1',
  completedToday: '/analytics/production',
} as const;

function plural(count: number, singular: string, pluralForm = `${singular}s`): string {
  return `${count} ${count === 1 ? singular : pluralForm}`;
}

const ROW_CLASS = 'grid grid-cols-2 gap-2 lg:grid-cols-4';

export function ExceptionTiles({ data }: { data: DashboardData }) {
  return (
    <section aria-labelledby="dashboard-exceptions-heading" data-tour="dashboard-stats">
      <h2 id="dashboard-exceptions-heading" className="sr-only">
        Exceptions
      </h2>
      <div className={ROW_CLASS}>
        <OverdueTile overdue={data.summary.overdue || 0} />
        <BlockedTile />
        <MachinesDownTile />
        <OpenNcrsTile />
      </div>
    </section>
  );
}

export function HealthTiles({ data }: { data: DashboardData }) {
  return (
    <section aria-labelledby="dashboard-health-heading">
      <h2 id="dashboard-health-heading" className="sr-only">
        Shop health
      </h2>
      <div className={ROW_CLASS}>
        <OnTimeTile />
        <DueSoonTile />
        <DashboardTile
          label="Active work orders"
          value={data.summary.active_work_orders || 0}
          detail="In progress"
          href={TILE_HREFS.activeWorkOrders}
        />
        <CompletedTodayTile completed={data.summary.completed_today ?? 0} />
      </div>
    </section>
  );
}

function OverdueTile({ overdue }: { overdue: number }) {
  const source = useSectionSource<WorkOrderBrowseResponse>('workOrdersOverdue');
  const oldest = sourceData(source)?.items[0];
  let detail = overdue === 0 ? 'Nothing past its due date' : 'Past their due date';
  if (overdue > 0 && oldest) {
    const days = oldest.due_date ? daysBetween(oldest.due_date, getCentralTodayISODate()) : null;
    detail = `Oldest ${oldest.work_order_number}${days != null && days > 0 ? ` · ${plural(days, 'day')} past due` : ''}`;
  }
  // The count is the heartbeat's, so a failed oldest-row lookup only loses the detail.
  return (
    <DashboardTile
      label="Overdue work orders"
      value={overdue}
      detail={detail}
      tone={exceptionTone(overdue, 'red')}
      href={TILE_HREFS.overdue}
    />
  );
}

function BlockedTile() {
  const source = useSectionSource<WallboardResponse>('wallboard');
  const wallboard = sourceData(source);
  const blockers = wallboard ? (wallboard.blocked_total ?? wallboard.blocked_wos.length) : null;
  const held = wallboard?.quality?.wos_on_hold ?? null;
  const total = blockers == null ? null : blockers + (held ?? 0);
  let detail = '';
  if (wallboard) {
    const parts: string[] = [];
    if (held != null) parts.push(`${held} on hold`);
    parts.push(plural(blockers ?? 0, 'open blocker'));
    const categories = new Map<string, number>();
    wallboard.blocked_wos.forEach(row => categories.set(row.category, (categories.get(row.category) ?? 0) + 1));
    const top = Array.from(categories.entries()).sort((a, b) => b[1] - a[1])[0];
    if (top) parts.push(`most: ${humanize(top[0]).toLowerCase()}`);
    detail = parts.join(' · ');
  }
  return (
    <DashboardTile
      label="Blocked / on hold"
      value={total ?? '—'}
      detail={detail}
      tone={exceptionTone(total, 'amber')}
      href={TILE_HREFS.blocked}
      state={source.state}
      notAvailable={source.notAvailable}
      errorTitle="shop status"
    />
  );
}

function downtimeMinutes(event: ActiveDowntimeEvent, nowMs: number): number | null {
  const start = toDate(event.start_time);
  return start ? Math.max(nowMs - start.getTime(), 0) / 60_000 : null;
}

function MachinesDownTile() {
  const source = useSectionSource<ActiveDowntimeEvent[]>('downtime');
  const { nowMs } = useDashboardWidgetEnv();
  const events = sourceData(source);
  const machines = events ? new Set(events.map(event => event.work_center_id)).size : null;
  let detail = '';
  if (events) {
    if (events.length === 0) detail = 'All machines up';
    else {
      // The machine down the longest (earliest start) leads.
      const longest = [...events].sort(
        (a, b) => (toDate(a.start_time)?.getTime() ?? 0) - (toDate(b.start_time)?.getTime() ?? 0)
      )[0];
      const minutes = downtimeMinutes(longest, nowMs);
      detail = [
        longest.work_center?.name ?? 'Machine',
        humanize(longest.category).toLowerCase(),
        minutes != null ? formatDuration(minutes) : null,
      ]
        .filter(Boolean)
        .join(' · ');
      if ((machines ?? 0) > 1) detail += ` · +${(machines ?? 1) - 1} more`;
    }
  }
  return (
    <DashboardTile
      label="Machines down"
      value={machines ?? '—'}
      detail={detail}
      tone={exceptionTone(machines, 'red')}
      href={TILE_HREFS.machinesDown}
      state={source.state}
      notAvailable={source.notAvailable}
      errorTitle="active downtime"
    />
  );
}

function OpenNcrsTile() {
  const source = useSectionSource<QualitySummaryData>('quality');
  const wallboard = sourceData(useSectionSource<WallboardResponse>('wallboard'));
  const { canOpen } = useDashboardWidgetEnv();
  const summary = sourceData(source);
  const openNcrs = summary ? (summary.open_ncrs ?? 0) : null;
  const parts: string[] = [];
  // CARs are part of the Quality screen; show them only to a viewer who may open it.
  if (summary && canOpen('/quality')) parts.push(`${plural(summary.open_cars ?? 0, 'CAR')} open`);
  const newest = wallboard?.quality?.newest_ncr_age_days;
  if (openNcrs && newest != null) parts.push(`newest ${plural(newest, 'day')} old`);
  return (
    <DashboardTile
      label="Open NCRs"
      value={openNcrs ?? '—'}
      detail={parts.join(' · ') || (openNcrs === 0 ? 'No open nonconformances' : '')}
      tone={exceptionTone(openNcrs, 'amber')}
      href={TILE_HREFS.openNcrs}
      state={source.state}
      notAvailable={source.notAvailable}
      errorTitle="quality"
    />
  );
}

function OnTimeTile() {
  const source = useSectionSource<KpiDashboardResponse>('deliveryKpis');
  const kpis = sourceData(source);
  // Shipped on time when the server sends it (the delivery the customer sees), else completion-based.
  const kpi = kpis ? (kpis.on_time_delivery_ship ?? kpis.on_time_delivery) : null;
  const value = kpi?.value ?? null;
  let detail = '';
  if (kpis) {
    const basis = kpis.on_time_delivery_ship ? 'Shipped on time' : 'Completed on time';
    if (value != null && kpi?.prior_value != null) {
      const delta = value - kpi.prior_value;
      const arrow = delta > 0 ? '▲' : delta < 0 ? '▼' : '';
      detail = `${basis} · ${arrow ? `${arrow} ` : ''}${Math.abs(delta).toFixed(1)} pts vs prior 30 days`;
    } else detail = basis;
  }
  return (
    <DashboardTile
      label="On-time delivery · 30 days"
      value={kpis ? (value == null ? 'n/a' : `${value.toFixed(0)}%`) : '—'}
      detail={detail}
      href={TILE_HREFS.onTime}
      state={source.state}
      notAvailable={source.notAvailable}
      errorTitle="delivery KPIs"
    />
  );
}

function DueSoonTile() {
  const source = useSectionSource<WorkOrderDueDatesResponse>('dueDates');
  const dueDates = sourceData(source);
  let value: number | null = null;
  let detail = '';
  if (dueDates) {
    // Placed in the 7-day window by promise date; carryover rows (already late) are not "due soon".
    const inWindow = dueDates.rows.filter(row => !row.is_overdue_carryover && row.risk !== 'complete');
    value = inWindow.length;
    const dueToday = inWindow.filter(row => row.basis_date === dueDates.today).length;
    const atRisk = inWindow.filter(row => row.risk === 'at_risk').length;
    detail = `${dueToday} due today · ${atRisk} at risk`;
  }
  return (
    <DashboardTile
      label="Due next 7 days"
      value={value ?? '—'}
      detail={detail}
      href={TILE_HREFS.dueSoon}
      state={source.state}
      notAvailable={source.notAvailable}
      errorTitle="due dates"
    />
  );
}

function CompletedTodayTile({ completed }: { completed: number }) {
  const wallboard = sourceData(useSectionSource<WallboardResponse>('wallboard'));
  const today = wallboard?.today;
  const detail = today
    ? `${plural(today.pieces_completed, 'piece')} · ${plural(today.wos_completed, 'work order')} finished`
    : 'Since the production day began';
  return (
    <DashboardTile label="Operations done today" value={completed} detail={detail} href={TILE_HREFS.completedToday} />
  );
}
