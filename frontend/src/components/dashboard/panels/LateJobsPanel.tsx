/**
 * Late and at-risk jobs — the `dueDates` source (the Due Dates page's own read: promise
 * basis, today through the next 6 days, late carryover included), filtered to the server's
 * `late` and `at_risk` classes and sorted by promise date (`must_ship_by`, else `due_date`),
 * oldest first.
 *
 * "Waiting on" is joined from the wallboard by work-order NUMBER (the wallboard carries no
 * id): an open blocker's category first, then a work-order hold, then a machine down at the
 * current operation, else the current operation itself. Without the wallboard it falls back
 * to the hold and the current operation.
 *
 * A row opens its work order (`/work-orders/:id`); the work-order number is the row's
 * keyboard-reachable link.
 */
import React, { useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { CheckCircleIcon } from '@heroicons/react/24/outline';
import { CockpitPanel } from '../../cockpit';
import { DataTable, EmptyState, StatusBadge, type DataTableColumn } from '../../ui';
import type { WallboardResponse } from '../../../types/wallboard';
import type { WorkOrderDueDateRow, WorkOrderDueDatesResponse } from '../../../types/workOrderDueDates';
import { addDays, formatMonthDay } from '../../dueDates/dueDateMath';
import { formatOperationLabel } from '../../../utils/operationLabel';
import { sourceData, useDashboardWidgetEnv, useSectionSource } from '../DashboardWidgetContext';
import {
  ForbiddenNotice,
  PanelAction,
  SourceBody,
  WidgetLink,
  WO_LINK_CLASS,
  WO_TEXT_CLASS,
  humanize,
  isStale,
} from '../shared';

/** Rows shown; the rest are one click away on the Due Dates board. */
export const LATE_JOBS_ROW_LIMIT = 12;
export const LATE_JOBS_BOARD_HREF = '/due-dates?view=board&only=risk';

export const workOrderHref = (id: number) => `/work-orders/${id}`;

interface LateJobRow extends WorkOrderDueDateRow {
  waitingOn: string;
}

function promiseOf(row: WorkOrderDueDateRow): string {
  return row.promise_date ?? row.basis_date;
}

function waitingOn(row: WorkOrderDueDateRow, wallboard: WallboardResponse | null): string {
  const blocker = wallboard?.blocked_wos.find(item => item.wo_number === row.work_order_number);
  if (blocker) return `Blocker: ${humanize(blocker.category).toLowerCase()}`;
  if (row.status === 'on_hold') return 'On hold';
  const job = wallboard?.jobs?.find(item => item.wo_number === row.work_order_number);
  if (job?.down) return 'Machine down';
  const op = row.current_operation;
  if (!op) return row.status === 'released' && row.progress_percent === 0 ? 'Not started' : '—';
  const label = `${formatOperationLabel(op.operation_number)} ${op.name}`.trim();
  if (job?.running) return `Running ${label}`;
  return `Queued: ${label}`;
}

function PromiseCell({ row, today }: { row: WorkOrderDueDateRow; today: string }) {
  const promise = promiseOf(row);
  if (row.risk === 'late') {
    return (
      <span className="whitespace-nowrap text-red-300">
        {formatMonthDay(promise)} · {row.days_late}d late
      </span>
    );
  }
  const when = promise === today ? 'Today' : promise === addDays(today, 1) ? 'Tomorrow' : formatMonthDay(promise);
  return <span className="whitespace-nowrap text-fd-amber">{when}</span>;
}

export function LateJobsPanel() {
  const source = useSectionSource<WorkOrderDueDatesResponse>('dueDates');
  const wallboard = sourceData(useSectionSource<WallboardResponse>('wallboard'));
  const { canOpen } = useDashboardWidgetEnv();
  const navigate = useNavigate();
  const dueDates = sourceData(source);

  const rows = useMemo<LateJobRow[]>(() => {
    if (!dueDates) return [];
    return dueDates.rows
      .filter(row => row.risk === 'late' || row.risk === 'at_risk')
      .sort(
        (a, b) => promiseOf(a).localeCompare(promiseOf(b)) || a.work_order_number.localeCompare(b.work_order_number)
      )
      .map(row => ({ ...row, waitingOn: waitingOn(row, wallboard) }));
  }, [dueDates, wallboard]);
  const shown = rows.slice(0, LATE_JOBS_ROW_LIMIT);
  const lateCount = rows.filter(row => row.risk === 'late').length;
  const today = dueDates?.today ?? '';

  const columns: DataTableColumn<LateJobRow>[] = [
    {
      key: 'work_order',
      header: 'Work order',
      render: row => (
        <WidgetLink
          href={workOrderHref(row.id)}
          className={`${WO_LINK_CLASS} whitespace-nowrap`}
          textClassName={`${WO_TEXT_CLASS} whitespace-nowrap`}
        >
          {row.work_order_number}
        </WidgetLink>
      ),
    },
    {
      key: 'part',
      header: 'Part',
      render: row => (
        <span className="block max-w-[10rem] truncate" title={row.part_name ?? undefined}>
          {row.part_number || '—'}
        </span>
      ),
    },
    {
      key: 'customer',
      header: 'Customer',
      render: row => <span className="block max-w-[10rem] truncate">{row.customer_name || '—'}</span>,
    },
    { key: 'promise', header: 'Promise', render: row => <PromiseCell row={row} today={today} /> },
    {
      key: 'status',
      header: 'Status',
      render: row => <StatusBadge status={row.status} className="whitespace-nowrap !text-[10px]" />,
    },
    {
      key: 'now_at',
      header: 'Now at',
      render: row => <span className="whitespace-nowrap">{row.current_operation?.work_center_name || '—'}</span>,
    },
    {
      key: 'waiting_on',
      header: 'Waiting on',
      render: row => (
        <span className="block max-w-[14rem] truncate" title={row.waitingOn}>
          {row.waitingOn}
        </span>
      ),
    },
  ];

  const subtitle = isStale(source.state)
    ? 'Last verified · refresh failed'
    : dueDates
      ? `${lateCount} late · ${rows.length - lateCount} at risk · by promise date`
      : 'By promise date (must-ship-by, else due date)';

  return (
    <CockpitPanel
      title="Late and at-risk jobs"
      subtitle={subtitle}
      footer={rows.length > shown.length ? `${shown.length} shown of ${rows.length}` : undefined}
      headerExtra={
        source.notAvailable ? undefined : (
          <PanelAction href={LATE_JOBS_BOARD_HREF} label="Due dates board" ariaLabel="Open the due dates board" />
        )
      }
    >
      {source.notAvailable ? (
        <ForbiddenNotice />
      ) : (
        <SourceBody
          state={source.state}
          loadingText="Loading late and at-risk jobs…"
          errorTitle="Due dates are unavailable"
        >
          {() =>
            rows.length === 0 ? (
              <EmptyState
                icon={CheckCircleIcon}
                title="Nothing late or at risk"
                description="Work orders past or in danger of missing their promise date appear here."
              />
            ) : (
              <DataTable
                columns={columns}
                data={shown}
                rowKey={row => row.id}
                dense
                onRowClick={row => {
                  const href = workOrderHref(row.id);
                  if (canOpen(href)) navigate(href);
                }}
              />
            )
          }
        </SourceBody>
      )}
    </CockpitPanel>
  );
}
