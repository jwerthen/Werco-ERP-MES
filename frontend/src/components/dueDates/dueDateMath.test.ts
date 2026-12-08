import {
  addDays,
  addMonths,
  boardColumnFor,
  boardColumns,
  boardFetchRange,
  bucketBoardRows,
  dayOfWeek,
  daysBetween,
  daysInRange,
  dueText,
  formatLongDate,
  formatMonthLabel,
  formatShortDate,
  isIsoDate,
  isIsoMonth,
  isWeekend,
  lastOfMonth,
  monthGridRange,
  monthGridWeeks,
  sortByRisk,
  startOfWeekMonday,
  startOfWeekSunday,
  timelineGeometry,
  toDayNumber,
} from './dueDateMath';
import { FIXTURE_TODAY, fixtureRows, makeDueDateRow } from '../../test-utils/dueDatesFixtures';

describe('calendar-date parsing never shifts a YYYY-MM-DD date', () => {
  const originalTz = process.env.TZ;
  afterEach(() => {
    process.env.TZ = originalTz;
  });

  it.each(['America/Chicago', 'Pacific/Kiritimati', 'Pacific/Pago_Pago', 'UTC'])(
    'keeps 2026-12-08 a Tuesday the 8th in %s',
    tz => {
      process.env.TZ = tz;
      expect(addDays('2026-12-08', 0)).toBe('2026-12-08');
      expect(dayOfWeek('2026-12-08')).toBe(2);
      expect(formatShortDate('2026-12-08')).toBe('Tue Dec 8');
      expect(monthGridRange('2026-12')).toEqual({ start: '2026-11-29', end: '2027-01-02' });
    }
  );

  it('round-trips through day numbers', () => {
    expect(toDayNumber('1970-01-01')).toBe(0);
    expect(addDays('1970-01-01', -1)).toBe('1969-12-31');
    expect(isIsoDate('2026-02-30')).toBe(false);
    expect(isIsoDate('2026-2-3')).toBe(false);
    expect(isIsoDate('2028-02-29')).toBe(true);
    expect(isIsoMonth('2026-13')).toBe(false);
    expect(isIsoMonth('2026-12')).toBe(true);
  });
});

describe('day arithmetic across month, year and DST edges', () => {
  it('steps exactly one calendar day across both 2026 US DST changes', () => {
    expect(addDays('2026-03-07', 1)).toBe('2026-03-08');
    expect(addDays('2026-03-08', 1)).toBe('2026-03-09');
    expect(addDays('2026-10-31', 1)).toBe('2026-11-01');
    expect(addDays('2026-11-01', 1)).toBe('2026-11-02');
    expect(daysBetween('2026-03-01', '2026-03-31')).toBe(30);
    expect(daysBetween('2026-10-25', '2026-11-08')).toBe(14);
  });

  it('crosses month and year boundaries and leap days', () => {
    expect(addDays('2026-12-31', 1)).toBe('2027-01-01');
    expect(addDays('2028-02-28', 1)).toBe('2028-02-29');
    expect(addDays('2027-02-28', 1)).toBe('2027-03-01');
    expect(lastOfMonth('2028-02')).toBe('2028-02-29');
    expect(lastOfMonth('2026-12')).toBe('2026-12-31');
    expect(addMonths('2026-12', 1)).toBe('2027-01');
    expect(addMonths('2026-01', -1)).toBe('2025-12');
    expect(addMonths('2026-05', -17)).toBe('2024-12');
    expect(daysInRange('2026-12-30', '2027-01-02')).toEqual(['2026-12-30', '2026-12-31', '2027-01-01', '2027-01-02']);
  });

  it('finds week starts and weekends', () => {
    expect(startOfWeekSunday('2026-12-08')).toBe('2026-12-06');
    expect(startOfWeekMonday('2026-12-08')).toBe('2026-12-07');
    expect(startOfWeekMonday('2026-12-13')).toBe('2026-12-07'); // a Sunday ends the Monday week
    expect(startOfWeekMonday('2026-12-07')).toBe('2026-12-07');
    expect(isWeekend('2026-12-12')).toBe(true);
    expect(isWeekend('2026-12-13')).toBe(true);
    expect(isWeekend('2026-12-14')).toBe(false);
  });

  it('formats labels without the Date parser', () => {
    expect(formatShortDate('2026-12-09')).toBe('Wed Dec 9');
    expect(formatLongDate('2026-12-09')).toBe('Wednesday, December 9, 2026');
    expect(formatMonthLabel('2027-01')).toBe('January 2027');
  });
});

describe('month grid range', () => {
  it('covers first Sunday to last Saturday', () => {
    expect(monthGridRange('2026-12')).toEqual({ start: '2026-11-29', end: '2027-01-02' });
    expect(monthGridWeeks('2026-12')).toHaveLength(5);
  });

  it('is exactly the month when it starts on Sunday and ends on Saturday', () => {
    expect(monthGridRange('2026-02')).toEqual({ start: '2026-02-01', end: '2026-02-28' });
    expect(monthGridWeeks('2026-02')).toHaveLength(4);
  });

  it('runs six weeks for a long month starting late in the week', () => {
    // May 2026 starts on a Friday and has 31 days.
    expect(monthGridRange('2026-05')).toEqual({ start: '2026-04-26', end: '2026-06-06' });
    const weeks = monthGridWeeks('2026-05');
    expect(weeks).toHaveLength(6);
    weeks.forEach(week => {
      expect(week).toHaveLength(7);
      expect(dayOfWeek(week[0])).toBe(0);
    });
  });
});

describe('due board bucketing', () => {
  it('fetches Monday of this week through eight weeks', () => {
    expect(boardFetchRange('2026-12-08')).toEqual({ start: '2026-12-07', end: '2027-01-31' });
    expect(boardFetchRange('2026-12-13')).toEqual({ start: '2026-12-07', end: '2027-01-31' });
  });

  it('labels the five columns with Monday-start week ranges', () => {
    const columns = boardColumns(FIXTURE_TODAY, '2027-01-31');
    expect(columns.map(c => c.key)).toEqual(['overdue', 'this_week', 'next_week', 'week_after', 'later']);
    expect(columns[1].range).toEqual({ start: '2026-12-07', end: '2026-12-13' });
    expect(columns[2].range).toEqual({ start: '2026-12-14', end: '2026-12-20' });
    expect(columns[3].range).toEqual({ start: '2026-12-21', end: '2026-12-27' });
    expect(columns[4].range).toEqual({ start: '2026-12-28', end: '2027-01-31' });
  });

  it('puts late rows in Overdue and the rest by week', () => {
    const row = (id: number, basis_date: string, extra: Partial<Parameters<typeof makeDueDateRow>[0]> = {}) =>
      makeDueDateRow({ id, basis_date, ...extra });
    expect(boardColumnFor(row(1, '2026-12-03', { risk: 'late', days_late: 5 }), FIXTURE_TODAY)).toBe('overdue');
    // A late carryover is Overdue; a carryover that is NOT late (an open job
    // dated before this week) belongs to This week, not to Overdue.
    expect(
      boardColumnFor(row(2, '2026-11-01', { risk: 'late', days_late: 37, is_overdue_carryover: true }), FIXTURE_TODAY)
    ).toBe('overdue');
    expect(
      boardColumnFor(row(9, '2026-11-20', { risk: 'not_released', is_overdue_carryover: true }), FIXTURE_TODAY)
    ).toBe('this_week');
    expect(boardColumnFor(row(10, '2026-12-01', { risk: 'on_track', is_overdue_carryover: true }), FIXTURE_TODAY)).toBe(
      'this_week'
    );
    expect(boardColumnFor(row(3, '2026-12-13'), FIXTURE_TODAY)).toBe('this_week');
    expect(boardColumnFor(row(4, '2026-12-07', { risk: 'complete' }), FIXTURE_TODAY)).toBe('this_week');
    expect(boardColumnFor(row(5, '2026-12-01', { risk: 'not_released' }), FIXTURE_TODAY)).toBe('this_week');
    expect(boardColumnFor(row(6, '2026-12-14'), FIXTURE_TODAY)).toBe('next_week');
    expect(boardColumnFor(row(7, '2026-12-27'), FIXTURE_TODAY)).toBe('week_after');
    expect(boardColumnFor(row(8, '2026-12-28'), FIXTURE_TODAY)).toBe('later');
  });

  it('sorts each column late → at risk → on track → not released → complete, then by date', () => {
    const buckets = bucketBoardRows(fixtureRows, FIXTURE_TODAY);
    expect(buckets.overdue.map(r => r.id)).toEqual([990, 1001]);
    expect(buckets.this_week.map(r => r.id)).toEqual([1002, 1003, 1006, 1004, 1005]);
    expect(buckets.next_week.map(r => r.id)).toEqual([1007]);
    expect(buckets.week_after.map(r => r.id)).toEqual([1008]);
    expect(buckets.later.map(r => r.id)).toEqual([1009]);
  });

  it('sortByRisk never mutates its input', () => {
    const input = [...fixtureRows];
    sortByRisk(input);
    expect(input).toEqual(fixtureRows);
  });

  it('describes the due date relative to today', () => {
    expect(
      dueText(makeDueDateRow({ id: 1, risk: 'late', days_late: 3, basis_date: '2026-12-05' }), FIXTURE_TODAY)
    ).toBe('3 days late');
    expect(
      dueText(makeDueDateRow({ id: 2, risk: 'late', days_late: 1, basis_date: '2026-12-07' }), FIXTURE_TODAY)
    ).toBe('1 day late');
    expect(dueText(makeDueDateRow({ id: 3, basis_date: FIXTURE_TODAY }), FIXTURE_TODAY)).toBe('Due today');
    expect(dueText(makeDueDateRow({ id: 4, basis_date: '2026-12-09' }), FIXTURE_TODAY)).toBe('Due tomorrow');
    expect(dueText(makeDueDateRow({ id: 5, basis_date: '2026-12-10' }), FIXTURE_TODAY)).toBe('Thu Dec 10');
  });
});

describe('timeline geometry', () => {
  const december = { start: '2026-12-01', end: '2026-12-31' };

  it("places the bar by the server's company-local days, never the datetime's Central day", () => {
    // A Tokyo company: 00:30Z on Dec 11 is Dec 11 in Tokyo (09:30 JST) but Dec 10 in Chicago.
    // The server judged the row at_risk against a Dec 10 promise on its Dec 11 planned end;
    // the bar must end on Dec 11 too, so the overrun stripe is there.
    const row = makeDueDateRow({
      id: 9,
      risk: 'at_risk',
      basis_date: '2026-12-10',
      planned_start: '2026-12-07T16:00:00Z',
      planned_end: '2026-12-11T00:30:00Z',
      planned_start_date: '2026-12-08',
      planned_end_date: '2026-12-11',
    });
    const geometry = timelineGeometry(row, december);
    expect(geometry.barStart).toBe('2026-12-08');
    expect(geometry.barEnd).toBe('2026-12-11');
    expect(geometry.bar).toEqual({ startIndex: 7, endIndex: 10 });
    expect(geometry.overrun).toEqual({ startIndex: 10, endIndex: 10 });
  });

  it('prefers the actual days over the planned days', () => {
    const row = makeDueDateRow({
      id: 10,
      basis_date: '2026-12-10',
      planned_start_date: '2026-12-01',
      planned_end_date: '2026-12-20',
      actual_start_date: '2026-12-03',
      actual_end_date: '2026-12-09',
    });
    expect(timelineGeometry(row, december).bar).toEqual({ startIndex: 2, endIndex: 8 });
  });

  it('places the bar, the diamond and the striped overrun past the basis date', () => {
    const row = makeDueDateRow({
      id: 1,
      basis_date: '2026-12-08',
      planned_start: '2026-12-02T14:00:00Z',
      planned_end: '2026-12-11T22:00:00Z',
    });
    const geometry = timelineGeometry(row, december);
    expect(geometry.bar).toEqual({ startIndex: 1, endIndex: 10 });
    expect(geometry.basisIndex).toBe(7);
    expect(geometry.overrun).toEqual({ startIndex: 8, endIndex: 10 });
    expect(geometry.unscheduled).toBe(false);
  });

  it('prefers actual over planned dates and has no overrun when the bar ends on time', () => {
    const row = makeDueDateRow({
      id: 2,
      basis_date: '2026-12-08',
      planned_start: '2026-12-01T14:00:00Z',
      planned_end: '2026-12-20T22:00:00Z',
      actual_start: '2026-12-03T14:00:00Z',
      actual_end: '2026-12-08T20:00:00Z',
    });
    const geometry = timelineGeometry(row, december);
    expect(geometry.bar).toMatchObject({ startIndex: 2, endIndex: 7 });
    expect(geometry.overrun).toBeNull();
  });

  it('clips a bar that runs off either edge of the window', () => {
    const row = makeDueDateRow({
      id: 3,
      basis_date: '2026-12-31',
      planned_start: '2026-11-20T14:00:00Z',
      planned_end: '2027-01-05T22:00:00Z',
    });
    const geometry = timelineGeometry(row, december);
    expect(geometry.bar).toEqual({ startIndex: 0, endIndex: 30 });
    expect(geometry.overrun).toBeNull(); // the overrun starts Jan 1, outside December
    expect(geometry.basisIndex).toBe(30);
  });

  it('flags a row with no planned or actual dates as not scheduled', () => {
    const geometry = timelineGeometry(makeDueDateRow({ id: 4, basis_date: '2026-12-15' }), december);
    expect(geometry.unscheduled).toBe(true);
    expect(geometry.bar).toBeNull();
    expect(geometry.basisIndex).toBe(14);
  });

  it('draws a single day when only one end is known and hides a bar wholly outside the window', () => {
    expect(
      timelineGeometry(
        makeDueDateRow({ id: 5, basis_date: '2026-12-15', planned_end: '2026-12-10T18:00:00Z' }),
        december
      ).bar
    ).toMatchObject({ startIndex: 9, endIndex: 9 });
    const outside = timelineGeometry(
      makeDueDateRow({
        id: 6,
        basis_date: '2026-12-03',
        planned_start: '2026-11-02T14:00:00Z',
        planned_end: '2026-11-10T22:00:00Z',
      }),
      december
    );
    expect(outside.bar).toBeNull();
    expect(outside.unscheduled).toBe(false);
    expect(outside.barStart).toBe('2026-11-02');
  });
});
