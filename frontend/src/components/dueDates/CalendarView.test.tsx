import React, { useState } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CalendarView, MAX_DAY_CHIPS } from './CalendarView';
import { FIXTURE_TODAY, makeDueDatesResponse } from '../../test-utils/dueDatesFixtures';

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
    // Dec 7–13, not complete: 1002, 1003, 1004, 1006.
    expect(within(tile('Due this week')).getByText('4')).toBeInTheDocument();
    expect(within(tile('Due this week')).getByText('Dec 7 – Dec 13')).toBeInTheDocument();
    expect(within(tile('Not released')).getByText('1')).toBeInTheDocument();
  });

  it('asks for a day when none is selected', () => {
    render(<Harness initialDay={null} />);
    expect(screen.getByRole('heading', { name: 'Select a day' })).toBeInTheDocument();
  });
});
