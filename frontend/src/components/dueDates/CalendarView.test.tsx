import React, { useState } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CalendarView, MAX_DAY_CHIPS, calendarKpis } from './CalendarView';
import { FIXTURE_TODAY, makeDueDateRow, makeDueDatesResponse } from '../../test-utils/dueDatesFixtures';

function Harness({ initialDay = FIXTURE_TODAY }: { initialDay?: string | null }) {
  const [day, setDay] = useState<string | null>(initialDay);
  return (
    <MemoryRouter>
      <CalendarView data={makeDueDatesResponse()} month="2026-12" selectedDay={day} onSelectDay={setDay} />
    </MemoryRouter>
  );
}

describe('CalendarView', () => {
  it('renders a Sun–Sat grid from the first Sunday to the last Saturday', () => {
    render(<Harness />);
    expect(screen.getByTestId('day-2026-11-29')).toBeInTheDocument();
    expect(screen.getByTestId('day-2027-01-02')).toBeInTheDocument();
    expect(screen.queryByTestId('day-2027-01-03')).not.toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /, 20(26|27)/ })).toHaveLength(35);
  });

  it(`shows at most ${MAX_DAY_CHIPS} chips per day, most urgent first, then "+N more"`, () => {
    render(<Harness />);
    const today = screen.getByTestId(`day-${FIXTURE_TODAY}`);
    const chips = within(today).getAllByTestId('day-chip');
    expect(chips).toHaveLength(MAX_DAY_CHIPS);
    expect(chips.map(chip => chip.textContent)).toEqual(['WO-1002 Bolt', 'WO-1003 Acme', 'WO-1006 No customer']);
    expect(within(today).getByText('+2 more')).toBeInTheDocument();
    expect(today).toHaveAccessibleName('Tuesday, December 8, 2026 (today): 5 work orders due');
    // The overdue carryover row is dated before the grid and lands on no day.
    expect(screen.queryByText(/WO-990/)).not.toBeInTheDocument();
  });

  it('lists the selected day in the side panel and updates it when another day is clicked', () => {
    render(<Harness />);
    const panel = screen.getByRole('complementary', { name: 'Selected day' });
    expect(within(panel).getByRole('heading', { name: 'Tuesday, December 8, 2026' })).toBeInTheDocument();
    const links = within(panel).getAllByRole('link');
    expect(links.map(link => link.textContent)).toEqual(['WO-1002', 'WO-1003', 'WO-1006', 'WO-1004', 'WO-1005']);
    expect(links[0]).toHaveAttribute('href', '/work-orders/1002');
    expect(within(panel).getByText('Bolt Industries · P-1002 · qty 8')).toBeInTheDocument();
    expect(within(panel).getByRole('progressbar', { name: 'WO-1002 percent complete' })).toHaveAttribute(
      'aria-valuenow',
      '80'
    );
    expect(screen.getByTestId(`day-${FIXTURE_TODAY}`)).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(screen.getByTestId('day-2026-12-03'));
    expect(screen.getByTestId('day-2026-12-03')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId(`day-${FIXTURE_TODAY}`)).toHaveAttribute('aria-pressed', 'false');
    expect(within(panel).getByRole('heading', { name: 'Thursday, December 3, 2026' })).toBeInTheDocument();
    expect(
      within(panel)
        .getAllByRole('link')
        .map(link => link.textContent)
    ).toEqual(['WO-1001']);
    expect(within(panel).getByText('Late')).toBeInTheDocument();
    expect(within(panel).getByText('5 days late')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('day-2026-12-04'));
    expect(within(panel).getByText('Nothing due on this day.')).toBeInTheDocument();
  });

  it('shows the four KPI tiles from the response', () => {
    render(<Harness />);
    const kpis = screen.getByTestId('due-dates-kpis');
    const tile = (label: string) => within(kpis).getByText(label).closest('.card') as HTMLElement;
    expect(within(tile('Overdue')).getByText('2')).toBeInTheDocument();
    expect(within(tile('At risk')).getByText('2')).toBeInTheDocument();
    // The grid's own Sun–Sat week, Dec 6–12, not complete: 1002, 1003, 1004, 1006.
    expect(within(tile('Due this week')).getByText('4')).toBeInTheDocument();
    expect(within(tile('Due this week')).getByText('Dec 6 – Dec 12')).toBeInTheDocument();
    expect(within(tile('Not released')).getByText('1')).toBeInTheDocument();
    // Late and at-risk take the exception color. Ordinary totals stay neutral.
    expect(within(tile('Overdue')).getByText('2')).toHaveClass('text-fd-red');
    expect(tile('Overdue').querySelector('svg')).toHaveClass('text-fd-red');
    expect(within(tile('At risk')).getByText('2')).toHaveClass('text-fd-amber');
    expect(tile('At risk').querySelector('svg')).toHaveClass('text-fd-amber');
    expect(tile('Due this week').querySelector('svg')).toHaveClass('text-fd-mute');
    expect(within(tile('Due this week')).getByText('4').className).not.toMatch(/text-fd-(red|amber|green|blue)/);
    expect(tile('Not released').querySelector('svg')).toHaveClass('text-fd-mute');
  });

  it('turns late and at-risk tiles green when both counts are zero', () => {
    render(
      <MemoryRouter>
        <CalendarView
          data={makeDueDatesResponse([])}
          month="2026-12"
          selectedDay={null}
          onSelectDay={() => undefined}
        />
      </MemoryRouter>
    );
    const kpis = screen.getByTestId('due-dates-kpis');
    const tile = (label: string) => within(kpis).getByText(label).closest('.card') as HTMLElement;
    expect(within(tile('Overdue')).getByText('0')).toHaveClass('text-fd-green');
    expect(tile('Overdue').querySelector('svg')).toHaveClass('text-fd-green');
    expect(within(tile('At risk')).getByText('0')).toHaveClass('text-fd-green');
    expect(tile('At risk').querySelector('svg')).toHaveClass('text-fd-green');
    expect(tile('Due this week').querySelector('svg')).toHaveClass('text-fd-mute');
    expect(tile('Not released').querySelector('svg')).toHaveClass('text-fd-mute');
  });

  it('labels only the selected-day panel "Selected day", not the KPI tiles', () => {
    render(<Harness />);
    const panel = screen.getByRole('complementary', { name: 'Selected day' });
    expect(within(panel).queryByTestId('due-dates-kpis')).not.toBeInTheDocument();
    expect(screen.getByTestId('due-dates-kpis')).toBeInTheDocument();
  });

  it('asks for a day when none is selected', () => {
    render(<Harness initialDay={null} />);
    expect(screen.getByRole('heading', { name: 'Select a day' })).toBeInTheDocument();
  });
});

describe('calendarKpis', () => {
  it('uses the grid week (Sun–Sat), so the last days of a month still count this week', () => {
    // Wednesday Dec 30 on the December grid (Nov 29 – Jan 2): the grid's last row
    // is Sun Dec 27 – Sat Jan 2, which is on the grid. A Monday week (Dec 28 – Jan 3)
    // would run past the grid and read "Current week not in view".
    const rows = [
      makeDueDateRow({ id: 1, basis_date: '2026-12-27' }),
      makeDueDateRow({ id: 2, basis_date: '2027-01-02' }),
      makeDueDateRow({ id: 3, basis_date: '2026-12-31', risk: 'complete' }),
      makeDueDateRow({ id: 4, basis_date: '2026-12-26' }),
    ];
    const kpis = calendarKpis(makeDueDatesResponse(rows, { today: '2026-12-30' }));
    expect(kpis.week).toEqual({ start: '2026-12-27', end: '2027-01-02', due: 2 });
  });

  it('counts Overdue over every late row, but At risk and Not released over in-view rows only', () => {
    const rows = [
      makeDueDateRow({ id: 1, risk: 'late', days_late: 2, basis_date: '2026-12-06' }),
      makeDueDateRow({ id: 2, risk: 'late', days_late: 30, basis_date: '2026-11-08', is_overdue_carryover: true }),
      makeDueDateRow({ id: 3, risk: 'at_risk', basis_date: '2026-12-15' }),
      makeDueDateRow({ id: 4, risk: 'at_risk', basis_date: '2026-11-01', is_overdue_carryover: true }),
      makeDueDateRow({ id: 5, risk: 'not_released', basis_date: '2026-12-20' }),
      makeDueDateRow({ id: 6, risk: 'not_released', basis_date: '2026-10-20', is_overdue_carryover: true }),
      makeDueDateRow({ id: 7, risk: 'not_released', basis_date: '2026-10-21', is_overdue_carryover: true }),
    ];
    const kpis = calendarKpis(makeDueDatesResponse(rows));
    expect(kpis.overdue).toBe(2);
    expect(kpis.atRisk).toBe(1);
    expect(kpis.notReleased).toBe(1);
  });

  it('carryover rows land on no day of the grid', () => {
    const rows = [
      makeDueDateRow({ id: 77, risk: 'not_released', basis_date: '2026-11-29', is_overdue_carryover: true }),
    ];
    render(
      <MemoryRouter>
        <CalendarView data={makeDueDatesResponse(rows)} month="2026-12" selectedDay={null} onSelectDay={() => {}} />
      </MemoryRouter>
    );
    expect(within(screen.getByTestId('day-2026-11-29')).queryByTestId('day-chip')).not.toBeInTheDocument();
  });
});
