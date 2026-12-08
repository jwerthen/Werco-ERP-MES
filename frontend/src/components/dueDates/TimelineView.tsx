import React, { useMemo } from 'react';
import { Link } from 'react-router-dom';
import type { DueDateBasis, WorkOrderDueDateRow, WorkOrderDueDatesResponse } from '../../types/workOrderDueDates';
import {
  type DateRange,
  dayOfWeek,
  daysBetween,
  daysInRange,
  formatMonthDay,
  formatRange,
  isWeekend,
  timelineGeometry,
} from './dueDateMath';
import { BASIS_LABEL, RISK_LABEL, RISK_STYLE, RiskLegend, partLabel, woLinkClass } from './risk';

export type TimelineGrouping = 'customer' | 'none';

/** Pixel width of one day column; the chart scrolls sideways when it does not fit. */
export const DAY_WIDTH = 26;
const LABEL_WIDTH = 240;
const ROW_HEIGHT = 44;

const WEEKDAY_LETTER = ['S', 'M', 'T', 'W', 'T', 'F', 'S'];
const NO_CUSTOMER = 'No customer';

const OVERRUN_STRIPES = 'repeating-linear-gradient(135deg, rgba(240,68,56,0.95) 0 4px, rgba(240,68,56,0.35) 4px 8px)';

interface TimelineViewProps {
  data: WorkOrderDueDatesResponse;
  window: DateRange;
  grouping: TimelineGrouping;
  onGroupingChange: (grouping: TimelineGrouping) => void;
}

interface Group {
  key: string;
  label: string | null;
  rows: WorkOrderDueDateRow[];
}

function byDateThenNumber(a: WorkOrderDueDateRow, b: WorkOrderDueDateRow) {
  return (
    a.basis_date.localeCompare(b.basis_date) ||
    a.work_order_number.localeCompare(b.work_order_number, undefined, { numeric: true })
  );
}

export function groupTimelineRows(rows: readonly WorkOrderDueDateRow[], grouping: TimelineGrouping): Group[] {
  const placed = rows.filter(row => !row.is_overdue_carryover).sort(byDateThenNumber);
  if (grouping === 'none') return [{ key: 'all', label: null, rows: placed }];
  const map = new Map<string, WorkOrderDueDateRow[]>();
  for (const row of placed) {
    const name = row.customer_name?.trim() || NO_CUSTOMER;
    const list = map.get(name);
    if (list) list.push(row);
    else map.set(name, [row]);
  }
  return Array.from(map.entries())
    .sort(([a], [b]) => {
      if (a === NO_CUSTOMER) return 1;
      if (b === NO_CUSTOMER) return -1;
      return a.localeCompare(b);
    })
    .map(([name, list]) => ({ key: name, label: name, rows: list }));
}

export function TimelineView({ data, window, grouping, onGroupingChange }: TimelineViewProps) {
  const days = useMemo(() => daysInRange(window.start, window.end), [window.start, window.end]);
  const groups = useMemo(() => groupTimelineRows(data.rows, grouping), [data.rows, grouping]);
  const trackWidth = days.length * DAY_WIDTH;
  const todayOffset = daysBetween(window.start, data.today);
  const todayInView = todayOffset >= 0 && todayOffset < days.length;

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div role="group" aria-label="Group rows by" className="inline-flex border border-fd-line rounded-sm">
          {(['customer', 'none'] as const).map(option => (
            <button
              key={option}
              type="button"
              aria-pressed={grouping === option}
              onClick={() => onGroupingChange(option)}
              className={`px-2.5 py-1 text-xs font-medium transition-colors ${
                grouping === option ? 'bg-fd-blue/20 text-fd-ink' : 'text-fd-mute hover:text-fd-ink'
              }`}
            >
              {option === 'customer' ? 'Customer' : 'None'}
            </button>
          ))}
        </div>
        <TimelineLegend basisLabel={BASIS_LABEL[data.basis] ?? 'Due date'} />
      </div>

      <div className="card card-flush overflow-x-auto !p-0" data-testid="timeline-scroll">
        <div className="relative" style={{ width: LABEL_WIDTH + trackWidth }}>
          {/* Header */}
          <div className="flex border-b border-fd-line bg-fd-panel">
            <div
              className="sticky left-0 z-30 shrink-0 border-r border-fd-line bg-fd-panel px-3 py-1.5 text-[10px] font-mono uppercase tracking-wider text-fd-mute"
              style={{ width: LABEL_WIDTH }}
            >
              Work order
            </div>
            <div className="flex" aria-hidden="true">
              {days.map(day => {
                const weekend = isWeekend(day);
                const isToday = day === data.today;
                return (
                  <div
                    key={day}
                    className={`flex flex-col items-center justify-center py-1 text-[10px] font-mono leading-tight ${
                      weekend ? 'bg-fd-sunken/70 text-fd-faint' : 'text-fd-mute'
                    } ${isToday ? '!text-fd-cyan font-semibold' : ''}`}
                    style={{ width: DAY_WIDTH }}
                  >
                    <span>{WEEKDAY_LETTER[dayOfWeek(day)]}</span>
                    <span className="tabular-nums">{Number(day.slice(8))}</span>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Body */}
          <div className="relative">
            {/* Weekend shading + today line, behind every row */}
            <div
              className="pointer-events-none absolute inset-y-0"
              style={{ left: LABEL_WIDTH, width: trackWidth }}
              aria-hidden="true"
            >
              {days.map((day, index) =>
                isWeekend(day) ? (
                  <div
                    key={day}
                    className="absolute inset-y-0 bg-fd-sunken/60"
                    style={{ left: index * DAY_WIDTH, width: DAY_WIDTH }}
                  />
                ) : null
              )}
              {todayInView && (
                <div
                  data-testid="timeline-today-line"
                  className="absolute inset-y-0 z-[5] w-px bg-fd-cyan"
                  style={{ left: todayOffset * DAY_WIDTH + DAY_WIDTH / 2 }}
                />
              )}
            </div>

            {groups.map(group => (
              <div key={group.key} role="group" aria-label={group.label ?? 'Work orders'}>
                {group.label !== null && (
                  <div className="relative flex border-b border-fd-line bg-fd-raised/70">
                    <div
                      className="sticky left-0 z-10 bg-fd-raised px-3 py-1 text-xs font-semibold text-fd-body-2"
                      style={{ width: LABEL_WIDTH }}
                    >
                      {group.label} <span className="font-mono text-fd-mute">· {group.rows.length}</span>
                    </div>
                  </div>
                )}
                {group.rows.map(row => (
                  <TimelineRow key={row.id} row={row} window={window} dayCount={days.length} basis={data.basis} />
                ))}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

/** A generous estimate of a tag's rendered width (10px text + padding + border), so a
 * tag that might not fit after its diamond is moved before it rather than clipped. */
const TAG_CHAR_WIDTH = 6;
const TAG_CHROME_WIDTH = 16;

/**
 * Where a row's tag (Not scheduled / Scheduled …) sits: just after the diamond when
 * it fits inside the track, otherwise right-anchored so it ends just before the
 * diamond. Exported for the tests.
 */
export function tagPlacement(
  text: string,
  basisIndex: number | null,
  dayCount: number
): { left: number } | { right: number } {
  if (basisIndex === null) return { left: 2 };
  const width = text.length * TAG_CHAR_WIDTH + TAG_CHROME_WIDTH;
  const left = (basisIndex + 1) * DAY_WIDTH + 2;
  if (left + width <= dayCount * DAY_WIDTH) return { left };
  return { right: (dayCount - basisIndex) * DAY_WIDTH + 2 };
}

function TimelineRow({
  row,
  window,
  dayCount,
  basis,
}: {
  row: WorkOrderDueDateRow;
  window: DateRange;
  dayCount: number;
  basis: DueDateBasis;
}) {
  const geometry = timelineGeometry(row, window);
  const { bar, overrun, basisIndex } = geometry;
  const workCenter = row.current_operation?.work_center_name;
  const progress = Math.max(0, Math.min(100, Number.isFinite(row.progress_percent) ? row.progress_percent : 0));
  const basisName = (BASIS_LABEL[basis] ?? 'Due date').toLowerCase();

  // A tag (Not scheduled / Scheduled …) sits beside the diamond, before it when it would overflow.
  let tag: string | null = null;
  if (geometry.unscheduled) tag = 'Not scheduled';
  else if (!bar && geometry.barStart && geometry.barEnd)
    tag = `Scheduled ${formatRange(geometry.barStart, geometry.barEnd)}`;

  const overrunDays = overrun && geometry.barEnd ? daysBetween(row.basis_date, geometry.barEnd) : 0;
  const summary = [
    RISK_LABEL[row.risk],
    geometry.unscheduled
      ? 'not scheduled'
      : geometry.barStart && geometry.barEnd
        ? `scheduled ${formatRange(geometry.barStart, geometry.barEnd)}`
        : null,
    `${basisName} ${formatMonthDay(row.basis_date)}`,
    overrunDays > 0 ? `runs ${overrunDays} ${overrunDays === 1 ? 'day' : 'days'} past ${basisName}` : null,
  ]
    .filter(Boolean)
    .join(', ');

  return (
    <div className="relative flex border-b border-fd-line last:border-b-0" data-testid={`timeline-row-${row.id}`}>
      <div
        className="sticky left-0 z-10 flex shrink-0 flex-col justify-center border-r border-fd-line bg-fd-panel px-3"
        style={{ width: LABEL_WIDTH, height: ROW_HEIGHT }}
      >
        <div className="flex items-center gap-2">
          <span aria-hidden="true" className={`h-2 w-2 shrink-0 rounded-[1px] ${RISK_STYLE[row.risk].solid}`} />
          <Link to={`/work-orders/${row.id}`} className={`${woLinkClass} text-xs`}>
            {row.work_order_number}
          </Link>
          <span className="truncate text-xs text-fd-body-2">{partLabel(row)}</span>
        </div>
        <p className="truncate pl-4 text-[10px] text-fd-mute">
          {workCenter || 'No open operation'} · {Math.round(progress)}%
        </p>
      </div>
      <div className="relative shrink-0" style={{ width: dayCount * DAY_WIDTH, height: ROW_HEIGHT }}>
        <span className="sr-only">{summary}</span>
        {bar && (
          <div
            data-testid="timeline-bar"
            className={`absolute top-[15px] h-3.5 overflow-hidden rounded-[2px] ${RISK_STYLE[row.risk].bar}`}
            style={{ left: bar.startIndex * DAY_WIDTH + 2, width: (bar.endIndex - bar.startIndex + 1) * DAY_WIDTH - 4 }}
          >
            <div
              data-testid="timeline-progress"
              className="absolute inset-y-0 left-0 bg-black/40"
              style={{ width: `${progress}%` }}
            />
          </div>
        )}
        {overrun && (
          <div
            data-testid="timeline-overrun"
            className="absolute top-[15px] h-3.5 rounded-[2px]"
            style={{
              left: overrun.startIndex * DAY_WIDTH,
              width: (overrun.endIndex - overrun.startIndex + 1) * DAY_WIDTH - 2,
              backgroundImage: OVERRUN_STRIPES,
            }}
          />
        )}
        {basisIndex !== null && (
          <div
            data-testid="timeline-diamond"
            className="absolute top-[16px] z-[6] h-3 w-3 rotate-45 border border-fd-canvas bg-fd-ink"
            style={{ left: basisIndex * DAY_WIDTH + DAY_WIDTH / 2 - 6 }}
          />
        )}
        {tag && (
          <span
            data-testid="timeline-tag"
            className={`absolute top-[12px] whitespace-nowrap rounded-[2px] px-1.5 py-0.5 text-[10px] text-fd-mute ${
              geometry.unscheduled ? 'border border-dashed border-fd-line-bright' : 'border border-fd-line'
            }`}
            style={tagPlacement(tag, basisIndex, dayCount)}
          >
            {tag}
          </span>
        )}
      </div>
    </div>
  );
}

function TimelineLegend({ basisLabel }: { basisLabel: string }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
      <RiskLegend />
      <ul aria-label="Timeline symbols" className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-fd-mute">
        <li className="flex items-center gap-1.5">
          <span aria-hidden="true" className="inline-block h-2.5 w-2.5 rotate-45 bg-fd-ink" />
          {basisLabel}
        </li>
        <li className="flex items-center gap-1.5">
          <span aria-hidden="true" className="inline-block h-2.5 w-4" style={{ backgroundImage: OVERRUN_STRIPES }} />
          Past {basisLabel.toLowerCase()}
        </li>
        <li className="flex items-center gap-1.5">
          <span aria-hidden="true" className="inline-block h-3 w-px bg-fd-cyan" />
          Today
        </li>
      </ul>
    </div>
  );
}
