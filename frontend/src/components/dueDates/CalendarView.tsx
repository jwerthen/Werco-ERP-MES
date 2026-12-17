import React, { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { CalendarDaysIcon, ClockIcon, DocumentTextIcon, ExclamationTriangleIcon } from '@heroicons/react/24/outline';
import { MiniStat } from '../cockpit';
import type { WorkOrderDueDateRow, WorkOrderDueDatesResponse } from '../../types/workOrderDueDates';
import {
  addDays,
  dueText,
  formatLongDate,
  formatRange,
  isWeekend,
  monthGridWeeks,
  monthOf,
  sortByRisk,
  startOfWeekSunday,
} from './dueDateMath';
import {
  ProgressBar,
  RISK_LABEL,
  RISK_STYLE,
  RiskBadge,
  formatQuantity,
  partLabel,
  shortCustomer,
  woLinkClass,
} from './risk';

/** Chips shown in one day cell before "+N more". */
export const MAX_DAY_CHIPS = 3;

const WEEKDAY_HEADERS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

interface CalendarViewProps {
  data: WorkOrderDueDatesResponse;
  month: string;
  selectedDay: string | null;
  onSelectDay: (day: string) => void;
}

export function CalendarView({ data, month, selectedDay, onSelectDay }: CalendarViewProps) {
  const weeks = useMemo(() => monthGridWeeks(month), [month]);

  const rowsByDay = useMemo(() => {
    const map = new Map<string, WorkOrderDueDateRow[]>();
    for (const row of data.rows) {
      // Carryover rows are dated outside the grid; they only feed the Overdue KPI.
      if (row.is_overdue_carryover) continue;
      const list = map.get(row.basis_date);
      if (list) list.push(row);
      else map.set(row.basis_date, [row]);
    }
    map.forEach((list, day) => map.set(day, sortByRisk(list)));
    return map;
  }, [data.rows]);

  const selectedRows = selectedDay ? (rowsByDay.get(selectedDay) ?? []) : [];

  return (
    <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_340px]">
      <div className="card card-flush overflow-x-auto !p-0">
        <div className="min-w-[640px]">
          <div className="grid grid-cols-7 border-b border-fd-line" aria-hidden="true">
            {WEEKDAY_HEADERS.map((label, index) => (
              <div
                key={label}
                className={`px-2 py-1.5 text-[10px] font-mono uppercase tracking-wider ${
                  index === 0 || index === 6 ? 'text-fd-faint' : 'text-fd-mute'
                }`}
              >
                {label}
              </div>
            ))}
          </div>
          <div role="group" aria-label="Month calendar">
            {weeks.map(week => (
              <div key={week[0]} className="grid grid-cols-7 border-b border-fd-line last:border-b-0">
                {week.map(day => (
                  <DayCell
                    key={day}
                    day={day}
                    inMonth={monthOf(day) === month}
                    isToday={day === data.today}
                    selected={day === selectedDay}
                    rows={rowsByDay.get(day) ?? []}
                    onSelect={onSelectDay}
                  />
                ))}
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="flex min-w-0 flex-col gap-3">
        <CalendarKpis data={data} />
        <aside className="card card-compact !p-0" aria-label="Selected day">
          <header className="border-b border-fd-line px-3 py-2">
            <h2 id="due-dates-day-heading" className="text-sm font-semibold text-fd-ink">
              {selectedDay ? formatLongDate(selectedDay) : 'Select a day'}
            </h2>
            {selectedDay && (
              <p className="text-xs text-fd-mute">
                {selectedRows.length} work {selectedRows.length === 1 ? 'order' : 'orders'} due
              </p>
            )}
          </header>
          {selectedDay && selectedRows.length === 0 && (
            <p className="px-3 py-4 text-xs text-fd-mute">Nothing due on this day.</p>
          )}
          {!selectedDay && (
            <p className="px-3 py-4 text-xs text-fd-mute">Pick a day in the calendar to list its work orders.</p>
          )}
          {selectedRows.length > 0 && (
            <ul className="divide-y divide-fd-line" data-testid="day-panel-list">
              {selectedRows.map(row => (
                <DayPanelRow key={row.id} row={row} today={data.today} />
              ))}
            </ul>
          )}
        </aside>
      </div>
    </div>
  );
}

function DayCell({
  day,
  inMonth,
  isToday,
  selected,
  rows,
  onSelect,
}: {
  day: string;
  inMonth: boolean;
  isToday: boolean;
  selected: boolean;
  rows: WorkOrderDueDateRow[];
  onSelect: (day: string) => void;
}) {
  const weekend = isWeekend(day);
  const shown = rows.slice(0, MAX_DAY_CHIPS);
  const more = rows.length - shown.length;
  const name = `${formatLongDate(day)}${isToday ? ' (today)' : ''}: ${
    rows.length === 0 ? 'no work orders due' : `${rows.length} work ${rows.length === 1 ? 'order' : 'orders'} due`
  }`;
  return (
    <button
      type="button"
      onClick={() => onSelect(day)}
      aria-pressed={selected}
      aria-label={name}
      data-testid={`day-${day}`}
      className={`flex min-h-[104px] min-w-0 flex-col gap-1 border-r border-fd-line p-1.5 text-left align-top transition-colors last:border-r-0 hover:bg-fd-raised focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-fd-blue ${
        weekend ? 'bg-fd-sunken/60' : ''
      } ${selected ? '!bg-fd-blue/10 ring-1 ring-inset ring-fd-blue' : ''}`}
    >
      <span
        className={`inline-flex h-6 w-6 items-center justify-center rounded-full font-mono text-xs tabular-nums ${
          isToday
            ? 'border border-fd-blue font-semibold text-fd-ink'
            : inMonth
              ? weekend
                ? 'text-fd-mute'
                : 'text-fd-body-2'
              : 'text-fd-faint'
        }`}
      >
        {Number(day.slice(8))}
      </span>
      {shown.map(row => (
        <span
          key={row.id}
          data-testid="day-chip"
          title={`${row.work_order_number} · ${row.customer_name || 'No customer'} · ${RISK_LABEL[row.risk]}`}
          className={`block truncate rounded-[2px] border-l-2 px-1 py-0.5 text-[11px] leading-tight text-fd-body-2 ${
            RISK_STYLE[row.risk].chip
          } ${inMonth ? '' : 'opacity-60'}`}
        >
          <span className="font-mono font-semibold">{row.work_order_number}</span>{' '}
          <span className="text-fd-mute">{shortCustomer(row.customer_name)}</span>
        </span>
      ))}
      {more > 0 && <span className="px-1 text-[11px] font-medium text-fd-mute">+{more} more</span>}
    </button>
  );
}

function DayPanelRow({ row, today }: { row: WorkOrderDueDateRow; today: string }) {
  const workCenter = row.current_operation?.work_center_name;
  return (
    <li className={`border-l-2 px-3 py-2 ${RISK_STYLE[row.risk].border}`}>
      <div className="flex items-center justify-between gap-2">
        <Link to={`/work-orders/${row.id}`} className={woLinkClass}>
          {row.work_order_number}
        </Link>
        <RiskBadge risk={row.risk} />
      </div>
      <p className="mt-0.5 truncate text-xs text-fd-body-2">
        {row.customer_name || 'No customer'} · {partLabel(row)} · qty {formatQuantity(row.quantity_ordered)}
      </p>
      <p className="mt-0.5 flex justify-between gap-2 text-[11px] text-fd-mute">
        <span className="truncate">{workCenter ? `At ${workCenter}` : 'No open operation'}</span>
        <span className="shrink-0">{dueText(row, today)}</span>
      </p>
      <div className="mt-1">
        <ProgressBar value={row.progress_percent} label={`${row.work_order_number} percent complete`} />
      </div>
    </li>
  );
}

export interface CalendarKpiValues {
  /** Every late row returned: the server also returns late jobs dated outside the grid. */
  overdue: number;
  /** In-view (non-carryover) rows only. */
  atRisk: number;
  notReleased: number;
  /** The grid's own Sunday–Saturday week holding `today`; null when that week is not on the grid. */
  week: { start: string; end: string; due: number } | null;
}

/** The four calendar KPI figures. Exported for the tests. */
export function calendarKpis(data: WorkOrderDueDatesResponse): CalendarKpiValues {
  const inView = data.rows.filter(row => !row.is_overdue_carryover);
  // The same Sunday-first weeks the grid draws, so the tile's week is one row of the grid.
  const weekStart = startOfWeekSunday(data.today);
  const weekEnd = addDays(weekStart, 6);
  const weekInView = weekStart >= data.start && weekEnd <= data.end;
  return {
    overdue: data.counts.late,
    atRisk: inView.filter(row => row.risk === 'at_risk').length,
    notReleased: inView.filter(row => row.risk === 'not_released').length,
    week: weekInView
      ? {
          start: weekStart,
          end: weekEnd,
          due: inView.filter(row => row.risk !== 'complete' && row.basis_date >= weekStart && row.basis_date <= weekEnd)
            .length,
        }
      : null,
  };
}

function CalendarKpis({ data }: { data: WorkOrderDueDatesResponse }) {
  const kpis = calendarKpis(data);
  const overdueHot = kpis.overdue > 0;
  const atRiskHot = kpis.atRisk > 0;
  return (
    <div className="grid grid-cols-2 gap-2" data-testid="due-dates-kpis">
      <MiniStat
        icon={ExclamationTriangleIcon}
        iconBg={overdueHot ? 'bg-fd-red/15' : 'bg-fd-green/15'}
        iconColor={overdueHot ? 'text-fd-red' : 'text-fd-green'}
        label="Overdue"
        value={kpis.overdue}
        valueColor={overdueHot ? 'text-fd-red' : 'text-fd-green'}
        subtitle="Past promise date"
      />
      <MiniStat
        icon={ClockIcon}
        iconBg={atRiskHot ? 'bg-fd-amber/15' : 'bg-fd-green/15'}
        iconColor={atRiskHot ? 'text-fd-amber' : 'text-fd-green'}
        label="At risk"
        value={kpis.atRisk}
        valueColor={atRiskHot ? 'text-fd-amber' : 'text-fd-green'}
        subtitle="In view"
      />
      <MiniStat
        icon={CalendarDaysIcon}
        iconBg="bg-fd-raised"
        iconColor="text-fd-mute"
        label="Due this week"
        value={kpis.week ? kpis.week.due : '—'}
        subtitle={kpis.week ? formatRange(kpis.week.start, kpis.week.end) : 'Current week not in view'}
      />
      <MiniStat
        icon={DocumentTextIcon}
        iconBg="bg-fd-raised"
        iconColor="text-fd-mute"
        label="Not released"
        value={kpis.notReleased}
        subtitle="In view"
      />
    </div>
  );
}
