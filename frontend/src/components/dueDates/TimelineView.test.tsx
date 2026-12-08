import React, { useState } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { DAY_WIDTH, TimelineView, type TimelineGrouping, groupTimelineRows } from './TimelineView';
import { fixtureRows, makeDueDatesResponse } from '../../test-utils/dueDatesFixtures';

const december = { start: '2026-12-01', end: '2026-12-31' };

function Harness() {
  const [grouping, setGrouping] = useState<TimelineGrouping>('customer');
  return (
    <MemoryRouter>
      <TimelineView
        data={makeDueDatesResponse(undefined, { start: december.start, end: december.end })}
        window={december}
        grouping={grouping}
        onGroupingChange={setGrouping}
      />
    </MemoryRouter>
  );
}

describe('TimelineView', () => {
  it('groups rows by customer with "No customer" last, and flattens on None', () => {
    render(<Harness />);
    const groups = screen.getAllByRole('group').filter(el => el.getAttribute('aria-label') !== 'Group rows by');
    expect(groups.map(group => group.getAttribute('aria-label'))).toEqual([
      'Acme Aerospace',
      'Bolt Industries',
      'No customer',
    ]);
    expect(screen.getByRole('button', { name: 'Customer' })).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(screen.getByRole('button', { name: 'None' }));
    expect(screen.getByRole('button', { name: 'None' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('group', { name: 'Acme Aerospace' })).not.toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Work orders' })).toBeInTheDocument();
  });

  it('leaves overdue carryover rows off the chart and orders by date', () => {
    const groups = groupTimelineRows(fixtureRows, 'none');
    expect(groups[0].rows.map(row => row.id)).not.toContain(990);
    expect(groups[0].rows[0].id).toBe(1001);
  });

  it('draws a bar with a progress fill and a striped overrun past the basis date', () => {
    render(<Harness />);
    const row = screen.getByTestId('timeline-row-1002');
    expect(within(row).getByRole('link', { name: 'WO-1002' })).toHaveAttribute('href', '/work-orders/1002');
    expect(within(row).getByText('Machining · 80%')).toBeInTheDocument();

    const bar = within(row).getByTestId('timeline-bar');
    expect(bar).toHaveStyle({ left: `${1 * DAY_WIDTH + 2}px`, width: `${10 * DAY_WIDTH - 4}px` });
    expect(bar.className).toContain('bg-fd-amber/80');
    expect(within(row).getByTestId('timeline-progress')).toHaveStyle({ width: '80%' });

    const overrun = within(row).getByTestId('timeline-overrun');
    expect(overrun).toHaveStyle({ left: `${8 * DAY_WIDTH}px` });
    expect(within(row).getByTestId('timeline-diamond')).toHaveStyle({ left: `${7 * DAY_WIDTH + DAY_WIDTH / 2 - 6}px` });
    expect(within(row).getByText(/runs 3 days past due/)).toBeInTheDocument();
  });

  it('has no overrun when the bar ends on time', () => {
    render(<Harness />);
    expect(within(screen.getByTestId('timeline-row-1003')).queryByTestId('timeline-overrun')).not.toBeInTheDocument();
    expect(within(screen.getByTestId('timeline-row-1001')).queryByTestId('timeline-overrun')).toBeInTheDocument();
  });

  it('tags a row with no planned dates "Not scheduled" next to its diamond', () => {
    render(<Harness />);
    const row = screen.getByTestId('timeline-row-1004');
    expect(within(row).queryByTestId('timeline-bar')).not.toBeInTheDocument();
    expect(within(row).getByTestId('timeline-diamond')).toBeInTheDocument();
    const tag = within(row).getByTestId('timeline-tag');
    expect(tag).toHaveTextContent('Not scheduled');
    expect(tag.className).toContain('border-dashed');
  });

  it('marks today and shades weekends; the chart scrolls sideways', () => {
    render(<Harness />);
    expect(screen.getByTestId('timeline-today-line')).toHaveStyle({ left: `${7 * DAY_WIDTH + DAY_WIDTH / 2}px` });
    expect(screen.getByTestId('timeline-scroll').className).toContain('overflow-x-auto');
    expect(screen.getByText('Promise date')).toBeInTheDocument();
  });
});
