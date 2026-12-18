/**
 * Machine status — one tile per active work center from the heartbeat
 * (`GET /shop-floor/dashboard`), classified in this order:
 *
 *  - Down     an open downtime event on the machine (`downtime` source; the wallboard's
 *             per-machine `down` when the viewer is not offered that source);
 *  - Running  someone is clocked into work there (the heartbeat's live assignments);
 *  - Blocked  an open blocker on work at that machine (the wallboard's `blocked_count`);
 *  - Idle     none of the above.
 *
 * A running tile names the job (linked to `/work-orders/:id`), the operator and the
 * operation's own progress (the same operation-scoped figure Live Shop Activity used).
 * When that clock-in is a laser nest, a second line — not the truncated work-order
 * line — names it: `CNC#` and the program number, or the CNC file name, `Rev` only
 * after a replacement, and the nest name when it differs from the CNC number. A
 * different nest checked in on the same machine is named there too. Extra people who
 * are not on a different nest stay "+N".
 * The machine name is a stretched link over the whole tile to the screen where its queue
 * is worked: the Dispatch Board's machine view filtered to it, or — for a viewer who cannot
 * dispatch — the Scheduling queue filtered to it.
 *
 * Tiles are not alphabetical. A running machine comes first: the Running label, a
 * heartbeat active operation, or someone clocked in, unless the tile is down or blocked.
 * Then a machine that is queued or otherwise not idle (idle with work waiting, and down
 * or blocked). Then an idle machine with nothing queued. Names are alphabetical only
 * inside each group, so a running machine stays above a queued one and a queued one
 * stays above an idle machine with nothing waiting.
 *
 * A wallboard active job can lag the heartbeat by a minute. It does not count as
 * running. With no heartbeat active operation and nobody clocked in, the tile already
 * says Idle and sorts with the idle machines. Work-center status is only available,
 * in use, maintenance, or offline, and a held work order is not a machine status.
 */
import React, { useMemo } from 'react';
import { WrenchScrewdriverIcon } from '@heroicons/react/24/outline';
import { CockpitPanel } from '../../cockpit';
import { EmptyState } from '../../ui';
import type { ActiveAssignment, DashboardData, WorkCenterStatus } from '../../../types';
import type { ActiveDowntimeEvent } from '../../../types/dashboardWidgetData';
import type { WallboardResponse, WallboardWorkCenter } from '../../../types/wallboard';
import { toDate } from '../../../utils/centralTime';
import { isRevisedNest, nestRevisionLabel } from '../../../utils/nestRevision';
import { operationTargetQuantity } from '../../../utils/operationQuantity';
import { sourceData, useDashboardWidgetEnv, useSectionSource } from '../DashboardWidgetContext';
import { PanelAction, WidgetLink, WO_LINK_CLASS, WO_TEXT_CLASS, formatDuration, humanize, isStale } from '../shared';
import { workOrderHref } from './LateJobsPanel';

export type MachineState = 'down' | 'running' | 'blocked' | 'idle';

const STATE_META: Record<MachineState, { label: string; dot: string; text: string; frame: string }> = {
  running: { label: 'Running', dot: 'bg-fd-green', text: 'text-fd-green', frame: 'border-fd-line' },
  down: { label: 'Down', dot: 'bg-fd-red', text: 'text-red-300', frame: 'border-fd-red/60 bg-fd-red/5' },
  blocked: { label: 'Blocked', dot: 'bg-fd-amber', text: 'text-fd-amber', frame: 'border-fd-amber/50' },
  idle: { label: 'Idle', dot: 'bg-slate-500', text: 'text-slate-400', frame: 'border-fd-line' },
};
const STATE_ORDER: MachineState[] = ['running', 'down', 'blocked', 'idle'];

function queuedCount(center: WorkCenterStatus, board: WallboardWorkCenter | null): number {
  return center.queued_operations ?? board?.queued_count ?? 0;
}

/**
 * 0 running, 1 queued or otherwise not idle, 2 idle with nothing queued.
 * The number is the only ordering between groups — a later name never lifts
 * a machine into an earlier group. Down and blocked stay in the middle group
 * because that is the tile's own state, even when someone is clocked in.
 * A wallboard job the heartbeat does not still show never opens the running group.
 */
function machineActivityBand(model: MachineTileModel): 0 | 1 | 2 {
  const clockedIn = model.assignments.length > 0 || model.center.active_people_count > 0;
  const heartbeatActive = model.center.active_operations > 0;
  const downOrBlocked = model.state === 'down' || model.state === 'blocked';
  if (model.state === 'running' || ((heartbeatActive || clockedIn) && !downOrBlocked)) return 0;
  if (downOrBlocked || queuedCount(model.center, model.wallboard) > 0) return 1;
  return 2;
}

function compareMachineTiles(a: MachineTileModel, b: MachineTileModel): number {
  const byBand = machineActivityBand(a) - machineActivityBand(b);
  if (byBand !== 0) return byBand;
  return (a.center.name || '').localeCompare(b.center.name || '');
}

/** The machine's own queue: Dispatch (machine view) when the viewer may dispatch, else Scheduling. */
export function machineHrefs(workCenterId: number): string[] {
  return [`/dispatch?view=machines&machine=${workCenterId}`, `/scheduling?work_center=${workCenterId}`];
}

export function firstOpenable(canOpen: (href: string) => boolean, hrefs: string[]): string | null {
  return hrefs.find(href => canOpen(href)) ?? null;
}

interface MachineTileModel {
  center: WorkCenterStatus;
  state: MachineState;
  assignments: ActiveAssignment[];
  downtime: ActiveDowntimeEvent | null;
  wallboard: WallboardWorkCenter | null;
}

function assignmentProgress(assignment: ActiveAssignment): { complete: number; target: number } {
  const hasOperation = assignment.operation.id != null;
  const target = hasOperation
    ? Number(
        assignment.operation.quantity_ordered ??
          operationTargetQuantity(assignment.operation, assignment.work_order.quantity_ordered)
      )
    : Number(assignment.work_order.quantity_ordered || 0);
  const complete = hasOperation
    ? Number(assignment.operation.quantity_complete || 0)
    : Number(assignment.work_order.quantity_complete || 0);
  return { complete, target };
}

function operatorName(user: ActiveAssignment['user']): string {
  if (user.display_name) return user.display_name;
  const tokens = (user.name || '').trim().split(/\s+/).filter(Boolean);
  if (tokens.length > 1) return `${tokens[0]} ${tokens[tokens.length - 1].charAt(0).toUpperCase()}.`;
  return tokens[0] || user.employee_id || 'Unknown';
}

type AssignmentNest = NonNullable<ActiveAssignment['operation']['laser_nest']>;

/** `CNC# 4101` when the program number is set, otherwise the CNC file name. */
function nestCncToken(nest: AssignmentNest): string | null {
  const cnc = nest.cnc_number?.trim();
  if (cnc) return `CNC# ${cnc}`;
  const file = nest.cnc_file_name?.trim();
  return file || null;
}

/** Lead nest only. Revision stays off until the nest has been replaced. */
function leadNestLabel(nest: AssignmentNest): string | null {
  const cnc = nest.cnc_number?.trim() ?? '';
  const name = nest.nest_name?.trim() ?? '';
  const parts = [
    nestCncToken(nest),
    isRevisedNest(nest.revision) ? `Rev ${nestRevisionLabel(nest.revision)}` : null,
    name && name !== cnc ? name : null,
  ].filter((part): part is string => Boolean(part));
  return parts.length > 0 ? parts.join(' · ') : null;
}

/**
 * The second line for a running tile, and how many extra people stay "+N".
 * No line unless the lead clock-in is a nest. Each other nest id is named once
 * by its CNC token, and every person on that named nest is covered by the name.
 * A coworker on the lead's own nest, and anyone not on a nest, stays in "+N".
 */
function runningNestSummary(assignments: ActiveAssignment[]): { nestLine: string | null; extraCount: number } {
  const leadNest = assignments[0]?.operation.laser_nest ?? null;
  if (!leadNest) return { nestLine: null, extraCount: Math.max(assignments.length - 1, 0) };

  const namedOthers = new Set<number>();
  const extras: string[] = [];
  let extraCount = 0;
  for (const assignment of assignments.slice(1)) {
    const nest = assignment.operation.laser_nest;
    const otherNest = Boolean(nest && nest.id != null && nest.id !== leadNest.id);
    if (otherNest && nest) {
      if (namedOthers.has(nest.id)) continue;
      const token = nestCncToken(nest) || nest.nest_name?.trim() || null;
      if (token) {
        namedOthers.add(nest.id);
        extras.push(token);
        continue;
      }
    }
    extraCount += 1;
  }
  const nestLine = [leadNestLabel(leadNest), ...extras].filter(Boolean).join(' · ') || null;
  return { nestLine, extraCount };
}

function MachineTile({ model, nowMs }: { model: MachineTileModel; nowMs: number }) {
  const { canOpen } = useDashboardWidgetEnv();
  const { center, state, assignments, downtime, wallboard } = model;
  const meta = STATE_META[state];
  const href = firstOpenable(canOpen, machineHrefs(center.id));
  const lead = assignments[0];
  const queued = center.queued_operations ?? wallboard?.queued_count ?? 0;
  const nestSummary = state === 'running' && lead ? runningNestSummary(assignments) : null;

  let detail: React.ReactNode;
  if (state === 'down') {
    const start = downtime ? toDate(downtime.start_time) : null;
    const minutes = start ? (nowMs - start.getTime()) / 60_000 : (wallboard?.down?.minutes ?? null);
    const category = downtime?.category ?? wallboard?.down?.category;
    detail = [
      category ? humanize(category) : 'Down',
      minutes != null ? formatDuration(Math.max(minutes, 0)) : null,
      `${queued} queued`,
    ]
      .filter(Boolean)
      .join(' · ');
  } else if (state === 'running' && lead) {
    const others = nestSummary?.extraCount ?? 0;
    detail = (
      <>
        <WidgetLink
          href={workOrderHref(lead.work_order.id)}
          className={`relative z-10 ${WO_LINK_CLASS}`}
          textClassName={WO_TEXT_CLASS}
        >
          {lead.work_order.work_order_number}
        </WidgetLink>
        <span className="text-slate-400">
          {' · '}
          {operatorName(lead.user)}
          {others > 0 ? ` +${others}` : ''}
        </span>
      </>
    );
  } else if (state === 'blocked') {
    const blockers = wallboard?.blocked_count ?? 0;
    detail = `${blockers} open blocker${blockers === 1 ? '' : 's'} · ${queued} queued`;
  } else {
    detail = `${queued} queued · nobody on it`;
  }

  const progress = state === 'running' && lead ? assignmentProgress(lead) : null;
  const percent = progress && progress.target > 0 ? Math.round((progress.complete / progress.target) * 100) : null;

  return (
    <li
      className={`relative flex min-w-0 flex-col gap-1 rounded-sm border p-2 ${meta.frame} hover:border-fd-line-bright`}
    >
      <div className="flex items-center justify-between gap-2">
        {href ? (
          <WidgetLink
            href={href}
            className="truncate text-sm font-semibold text-white after:absolute after:inset-0 after:content-[''] focus:outline-none focus-visible:after:ring-2 focus-visible:after:ring-fd-blue"
            title={`${center.name} — open its queue`}
          >
            {center.name}
          </WidgetLink>
        ) : (
          <span className="truncate text-sm font-semibold text-white">{center.name}</span>
        )}
        <span className={`flex flex-shrink-0 items-center gap-1 text-[10px] font-semibold uppercase ${meta.text}`}>
          <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full ${meta.dot}`} />
          {meta.label}
        </span>
      </div>
      <p className="truncate text-xs text-slate-400">{detail}</p>
      {nestSummary?.nestLine && (
        <p className="break-words font-mono text-xs text-slate-300">{nestSummary.nestLine}</p>
      )}
      {progress && (
        <div className="flex items-center gap-2">
          <div className="h-1 flex-1 rounded-sm bg-slate-800">
            <div className="h-1 rounded-sm bg-fd-green" style={{ width: `${Math.min(100, percent ?? 0)}%` }} />
          </div>
          <span className="text-[10px] tabular-nums text-slate-400">
            {progress.complete}/{progress.target || 0}
          </span>
        </div>
      )}
    </li>
  );
}

export function MachineStatusPanel({ data }: { data: DashboardData }) {
  const downtimeSource = useSectionSource<ActiveDowntimeEvent[]>('downtime');
  const wallboardSource = useSectionSource<WallboardResponse>('wallboard');
  const { nowMs, canOpen } = useDashboardWidgetEnv();
  const downtimeEvents = sourceData(downtimeSource);
  const wallboard = sourceData(wallboardSource);

  const models = useMemo<MachineTileModel[]>(() => {
    const byCenter = new Map<number, ActiveAssignment[]>();
    (data.active_assignments || []).forEach(assignment => {
      const id = assignment.work_center?.id;
      if (id == null) return;
      byCenter.set(id, [...(byCenter.get(id) ?? []), assignment]);
    });
    return [...(data.work_centers || [])]
      .map(center => {
        const assignments = byCenter.get(center.id) ?? [];
        const downtime = downtimeEvents?.find(event => event.work_center_id === center.id) ?? null;
        const board = wallboard?.work_centers.find(item => item.id === center.id) ?? null;
        const isDown = downtimeEvents ? downtime != null : Boolean(board?.down);
        const state: MachineState = isDown
          ? 'down'
          : assignments.length > 0 || center.active_people_count > 0
            ? 'running'
            : (board?.blocked_count ?? 0) > 0
              ? 'blocked'
              : 'idle';
        return { center, state, assignments, downtime, wallboard: board };
      })
      .sort(compareMachineTiles);
  }, [data, downtimeEvents, wallboard]);

  const counts = STATE_ORDER.map(state => ({ state, count: models.filter(model => model.state === state).length }));
  const headerHref = firstOpenable(canOpen, ['/dispatch?view=machines', '/scheduling']);
  const stale = isStale(downtimeSource.state) || isStale(wallboardSource.state);

  return (
    <CockpitPanel
      title="Machine status"
      subtitle={stale ? 'Last verified · refresh failed' : `${models.length} machine${models.length === 1 ? '' : 's'}`}
      headerExtra={
        headerHref ? (
          <PanelAction
            href={headerHref}
            label={headerHref.startsWith('/dispatch') ? 'Dispatch board' : 'Scheduling'}
            ariaLabel={
              headerHref.startsWith('/dispatch') ? 'Open the dispatch board' : 'Open machine queues in scheduling'
            }
          />
        ) : undefined
      }
    >
      {models.length === 0 ? (
        <EmptyState
          icon={WrenchScrewdriverIcon}
          title="No machines set up"
          description="Active work centers appear here with what each one is running."
        />
      ) : (
        <div className="space-y-2">
          <ul aria-label="Machines" className="grid grid-cols-1 gap-1.5 sm:grid-cols-2 lg:grid-cols-1 2xl:grid-cols-2">
            {models.map(model => (
              <MachineTile key={model.center.id} model={model} nowMs={nowMs} />
            ))}
          </ul>
          <ul aria-label="Machine status legend" className="flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-slate-400">
            {counts.map(({ state, count }) => (
              <li key={state} className="flex items-center gap-1">
                <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full ${STATE_META[state].dot}`} />
                {STATE_META[state].label} <span className="tabular-nums text-slate-300">{count}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </CockpitPanel>
  );
}
