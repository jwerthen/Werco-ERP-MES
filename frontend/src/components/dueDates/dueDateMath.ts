/**
 * Pure calendar arithmetic for the Due Dates page, on `YYYY-MM-DD` strings.
 *
 * Every date the due-dates endpoint returns is a company-local CALENDAR date.
 * `new Date('2026-12-08')` is UTC midnight — the evening of Dec 7 in Central —
 * so nothing here ever hands such a string to the Date parser. Dates are turned
 * into a day number (days since 1970-01-01) through `Date.UTC` from their parts
 * and back through the `getUTC*` getters, which makes the arithmetic identical
 * in every viewer timezone and immune to DST (a day is always exactly one step).
 *
 * Nothing here converts a datetime to a day either: the timeline places bars by
 * the server's company-local `planned_*_date` / `actual_*_date` fields, the same
 * days the server's `at_risk` rule judged, so a company outside Central cannot
 * see a bar land a day off from its risk class.
 */
import type { DueDateRisk, WorkOrderDueDateRow } from '../../types/workOrderDueDates';

const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;
const ISO_MONTH = /^(\d{4})-(\d{2})$/;
const MS_PER_DAY = 86_400_000;

const WEEKDAY_SHORT = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const WEEKDAY_LONG = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const MONTH_LONG = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
];

const pad = (value: number) => String(value).padStart(2, '0');

/** True for a real calendar date in `YYYY-MM-DD` form (rejects `2026-02-30`). */
export function isIsoDate(value: unknown): value is string {
  if (typeof value !== 'string') return false;
  const match = ISO_DATE.exec(value);
  if (!match) return false;
  const [, y, m, d] = match;
  return fromDayNumber(Date.UTC(Number(y), Number(m) - 1, Number(d)) / MS_PER_DAY) === value;
}

/** True for a real month in `YYYY-MM` form. */
export function isIsoMonth(value: unknown): value is string {
  if (typeof value !== 'string') return false;
  const match = ISO_MONTH.exec(value);
  return !!match && Number(match[2]) >= 1 && Number(match[2]) <= 12;
}

/** Days since 1970-01-01 for a `YYYY-MM-DD` date. Throws on a malformed string. */
export function toDayNumber(date: string): number {
  const match = ISO_DATE.exec(date);
  if (!match) throw new Error(`Not a YYYY-MM-DD date: ${date}`);
  return Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])) / MS_PER_DAY;
}

export function fromDayNumber(day: number): string {
  const d = new Date(day * MS_PER_DAY);
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
}

export function addDays(date: string, days: number): string {
  return fromDayNumber(toDayNumber(date) + days);
}

/** `to − from` in whole calendar days. */
export function daysBetween(from: string, to: string): number {
  return toDayNumber(to) - toDayNumber(from);
}

/** 0 = Sunday … 6 = Saturday. 1970-01-01 was a Thursday. */
export function dayOfWeek(date: string): number {
  return (((toDayNumber(date) + 4) % 7) + 7) % 7;
}

export function isWeekend(date: string): boolean {
  const dow = dayOfWeek(date);
  return dow === 0 || dow === 6;
}

export function startOfWeekSunday(date: string): string {
  return addDays(date, -dayOfWeek(date));
}

export function startOfWeekMonday(date: string): string {
  return addDays(date, -((dayOfWeek(date) + 6) % 7));
}

/** Inclusive list of every date from `start` to `end`. */
export function daysInRange(start: string, end: string): string[] {
  const first = toDayNumber(start);
  const last = toDayNumber(end);
  const out: string[] = [];
  for (let day = first; day <= last; day += 1) out.push(fromDayNumber(day));
  return out;
}

export function monthOf(date: string): string {
  return date.slice(0, 7);
}

export function firstOfMonth(month: string): string {
  return `${month}-01`;
}

export function lastOfMonth(month: string): string {
  return addDays(firstOfMonth(addMonths(month, 1)), -1);
}

export function addMonths(month: string, delta: number): string {
  const match = ISO_MONTH.exec(month);
  if (!match) throw new Error(`Not a YYYY-MM month: ${month}`);
  const index = Number(match[1]) * 12 + (Number(match[2]) - 1) + delta;
  return `${Math.floor(index / 12)}-${pad((index % 12) + 1)}`;
}

/** "December 2026". */
export function formatMonthLabel(month: string): string {
  const match = ISO_MONTH.exec(month);
  if (!match) return month;
  return `${MONTH_LONG[Number(match[2]) - 1]} ${match[1]}`;
}

/** "Wed Dec 9" — the board's due text and every compact date label. */
export function formatShortDate(date: string): string {
  const [, , m, d] = ISO_DATE.exec(date) ?? [];
  if (!m) return date;
  return `${WEEKDAY_SHORT[dayOfWeek(date)]} ${MONTH_SHORT[Number(m) - 1]} ${Number(d)}`;
}

/** "Dec 9". */
export function formatMonthDay(date: string): string {
  const [, , m, d] = ISO_DATE.exec(date) ?? [];
  if (!m) return date;
  return `${MONTH_SHORT[Number(m) - 1]} ${Number(d)}`;
}

/** "Wednesday, December 9, 2026" — accessible names. */
export function formatLongDate(date: string): string {
  const [, y, m, d] = ISO_DATE.exec(date) ?? [];
  if (!m) return date;
  return `${WEEKDAY_LONG[dayOfWeek(date)]}, ${MONTH_LONG[Number(m) - 1]} ${Number(d)}, ${y}`;
}

/** "Dec 7 – Dec 13". */
export function formatRange(start: string, end: string): string {
  return start === end ? formatMonthDay(start) : `${formatMonthDay(start)} – ${formatMonthDay(end)}`;
}

export interface DateRange {
  start: string;
  end: string;
}

/** The calendar grid for a month: the Sunday on/before the 1st to the Saturday on/after the last day. */
export function monthGridRange(month: string): DateRange {
  const start = startOfWeekSunday(firstOfMonth(month));
  const last = lastOfMonth(month);
  return { start, end: addDays(last, 6 - dayOfWeek(last)) };
}

/** The grid's dates split into Sunday-first weeks. */
export function monthGridWeeks(month: string): string[][] {
  const { start, end } = monthGridRange(month);
  const days = daysInRange(start, end);
  const weeks: string[][] = [];
  for (let i = 0; i < days.length; i += 7) weeks.push(days.slice(i, i + 7));
  return weeks;
}

/** Number of weeks the due board fetches from the Monday of today's week. */
export const BOARD_WEEKS = 8;

/** The due board's fetch window: Monday of `today`'s week through 8 weeks later (inclusive). */
export function boardFetchRange(today: string): DateRange {
  const start = startOfWeekMonday(today);
  return { start, end: addDays(start, BOARD_WEEKS * 7 - 1) };
}

/** A server calendar day, or null when absent or malformed. */
function serverDay(date: string | null | undefined): string | null {
  return isIsoDate(date) ? date : null;
}

// ---------------------------------------------------------------------------
// Risk ordering
// ---------------------------------------------------------------------------

/** Most urgent first: the board's and the calendar chips' sort order. */
export const RISK_ORDER: DueDateRisk[] = ['late', 'at_risk', 'on_track', 'not_released', 'complete'];

const riskRank = (risk: DueDateRisk) => {
  const index = RISK_ORDER.indexOf(risk);
  return index === -1 ? RISK_ORDER.length : index;
};

/** Risk (late first), then basis date, then work-order number. Returns a new array. */
export function sortByRisk(rows: readonly WorkOrderDueDateRow[]): WorkOrderDueDateRow[] {
  return [...rows].sort(
    (a, b) =>
      riskRank(a.risk) - riskRank(b.risk) ||
      a.basis_date.localeCompare(b.basis_date) ||
      a.work_order_number.localeCompare(b.work_order_number, undefined, { numeric: true })
  );
}

// ---------------------------------------------------------------------------
// Due board
// ---------------------------------------------------------------------------

export type BoardColumnKey = 'overdue' | 'this_week' | 'next_week' | 'week_after' | 'later';

export interface BoardColumn {
  key: BoardColumnKey;
  label: string;
  /** Inclusive date range the column covers; null for Overdue (judged by risk). */
  range: DateRange | null;
}

/** The five board columns relative to `today` (Monday-start weeks). `end` closes Later. */
export function boardColumns(today: string, end: string): BoardColumn[] {
  const monday = startOfWeekMonday(today);
  return [
    { key: 'overdue', label: 'Overdue', range: null },
    { key: 'this_week', label: 'This week', range: { start: monday, end: addDays(monday, 6) } },
    { key: 'next_week', label: 'Next week', range: { start: addDays(monday, 7), end: addDays(monday, 13) } },
    { key: 'week_after', label: 'Week after', range: { start: addDays(monday, 14), end: addDays(monday, 20) } },
    { key: 'later', label: 'Later', range: { start: addDays(monday, 21), end } },
  ];
}

/**
 * Which board column a row lands in. Late rows are always Overdue, wherever
 * their date falls; every other row goes by the week of its basis date.
 */
export function boardColumnFor(row: WorkOrderDueDateRow, today: string): BoardColumnKey {
  if (row.risk === 'late') return 'overdue';
  const monday = startOfWeekMonday(today);
  const offset = daysBetween(monday, row.basis_date);
  // A non-late row dated before this week (a draft past its date, a job whose
  // due date passed but whose must-ship-by has not, or a completed job) still
  // belongs to the current week rather than vanishing off the board.
  if (offset < 7) return 'this_week';
  if (offset < 14) return 'next_week';
  if (offset < 21) return 'week_after';
  return 'later';
}

/** Bucket rows into the five columns, each sorted by risk then date. */
export function bucketBoardRows(
  rows: readonly WorkOrderDueDateRow[],
  today: string
): Record<BoardColumnKey, WorkOrderDueDateRow[]> {
  const buckets: Record<BoardColumnKey, WorkOrderDueDateRow[]> = {
    overdue: [],
    this_week: [],
    next_week: [],
    week_after: [],
    later: [],
  };
  for (const row of rows) buckets[boardColumnFor(row, today)].push(row);
  (Object.keys(buckets) as BoardColumnKey[]).forEach(key => {
    buckets[key] = sortByRisk(buckets[key]);
  });
  return buckets;
}

/** "3 days late", "1 day late", "Due today", "Due tomorrow", or "Wed Dec 9". */
export function dueText(row: WorkOrderDueDateRow, today: string): string {
  if (row.risk === 'late') {
    const days = row.days_late > 0 ? row.days_late : daysBetween(row.promise_date ?? row.basis_date, today);
    if (days > 0) return `${days} ${days === 1 ? 'day' : 'days'} late`;
  }
  if (row.basis_date === today) return 'Due today';
  if (row.basis_date === addDays(today, 1)) return 'Due tomorrow';
  return formatShortDate(row.basis_date);
}

// ---------------------------------------------------------------------------
// Timeline (Gantt)
// ---------------------------------------------------------------------------

/** A span of day-column indexes, both ends inclusive, already clipped to the window. */
export interface DaySpan {
  startIndex: number;
  endIndex: number;
}

export interface TimelineGeometry {
  /** Unclipped bar dates (company-local days from the server), or null when the row has no planned/actual dates. */
  barStart: string | null;
  barEnd: string | null;
  /** The bar clipped to the window; null when unscheduled or wholly outside it. */
  bar: DaySpan | null;
  /** The part of the bar after the basis date, clipped; null when the bar ends on/before it. */
  overrun: DaySpan | null;
  /** Day index of the basis date; null when it falls outside the window. */
  basisIndex: number | null;
  /** True when the row carries no planned or actual dates at all. */
  unscheduled: boolean;
}

function clip(start: number, end: number, size: number): DaySpan | null {
  if (end < 0 || start > size - 1 || end < start) return null;
  return { startIndex: Math.max(0, start), endIndex: Math.min(size - 1, end) };
}

/**
 * Where a row's bar, overrun and diamond sit in a window of day columns.
 * The bar runs from `actual_start_date ?? planned_start_date` to
 * `actual_end_date ?? planned_end_date` — the server's company-local days, never
 * a day re-derived from the datetimes here; a row with only one end is drawn as
 * that single day.
 */
export function timelineGeometry(row: WorkOrderDueDateRow, window: DateRange): TimelineGeometry {
  const size = daysBetween(window.start, window.end) + 1;
  const basisOffset = daysBetween(window.start, row.basis_date);
  const basisIndex = basisOffset >= 0 && basisOffset < size ? basisOffset : null;

  let barStart = serverDay(row.actual_start_date ?? row.planned_start_date);
  let barEnd = serverDay(row.actual_end_date ?? row.planned_end_date);
  if (!barStart && !barEnd) {
    return { barStart: null, barEnd: null, bar: null, overrun: null, basisIndex, unscheduled: true };
  }
  barStart = barStart ?? (barEnd as string);
  barEnd = barEnd ?? barStart;
  if (barEnd < barStart) barEnd = barStart;

  const startOffset = daysBetween(window.start, barStart);
  const endOffset = daysBetween(window.start, barEnd);
  const bar = clip(startOffset, endOffset, size);

  const overrun = barEnd > row.basis_date ? clip(Math.max(basisOffset + 1, startOffset), endOffset, size) : null;

  return { barStart, barEnd, bar, overrun, basisIndex, unscheduled: false };
}
