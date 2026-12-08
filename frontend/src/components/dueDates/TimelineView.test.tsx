import React, { useState } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { DAY_WIDTH, TimelineView, type TimelineGrouping, groupTimelineRows, tagPlacement } from './TimelineView';
import { fixtureRows, makeDueDateRow, makeDueDatesResponse } from '../../test-utils/dueDatesFixtures';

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
    expect(within(row).getByText(/promise date Dec 8, runs 3 days past promise date/)).toBeInTheDocument();
  });

  it("draws the overrun on the server's company-local day, not the datetime's Central day", () => {
    // A Tokyo company: 00:30Z on Dec 11 is Dec 11 there but Dec 10 in Chicago. The server
    // called the row at_risk on its Dec 11 planned end; the stripe must agree.
    const row = makeDueDateRow({
      id: 7101,
      risk: 'at_risk',
      basis_date: '2026-12-10',
      planned_start: '2026-12-07T16:00:00Z',
      planned_end: '2026-12-11T00:30:00Z',
      planned_start_date: '2026-12-08',
      planned_end_date: '2026-12-11',
    });
    render(
      <MemoryRouter>
        <TimelineView
          data={makeDueDatesResponse([row], { start: december.start, end: december.end })}
          window={december}
          grouping="none"
          onGroupingChange={() => {}}
        />
      </MemoryRouter>
    );
    const line = within(screen.getByTestId('timeline-row-7101'));
    expect(line.getByTestId('timeline-bar')).toHaveStyle({
      left: `${7 * DAY_WIDTH + 2}px`,
      width: `${4 * DAY_WIDTH - 4}px`,
    });
    expect(line.getByTestId('timeline-overrun')).toHaveStyle({ left: `${10 * DAY_WIDTH}px` });
    expect(line.getByText(/runs 1 day past promise date/)).toBeInTheDocument();
  });

  it('names the basis in the screen-reader overrun text', () => {
    const row = makeDueDateRow({
      id: 7001,
      basis_date: '2026-12-10',
      must_ship_by: '2026-12-10',
      planned_start: '2026-12-08T14:00:00Z',
      planned_end: '2026-12-11T22:00:00Z',
    });
    render(
      <MemoryRouter>
        <TimelineView
          data={makeDueDatesResponse([row], { basis: 'ship', start: december.start, end: december.end })}
          window={december}
          grouping="none"
          onGroupingChange={() => {}}
        />
      </MemoryRouter>
    );
    const line = within(screen.getByTestId('timeline-row-7001'));
    expect(line.getByText(/must ship by Dec 10, runs 1 day past must ship by/)).toBeInTheDocument();
    expect(line.queryByText(/past due/)).not.toBeInTheDocument();
  });

  it('never lets a tag run off the right edge: it moves before the diamond when it would overflow', () => {
    const rows = [
      // A draft due Dec 29 with no planned dates (the case seen clipped in the browser).
      makeDueDateRow({ id: 8001, risk: 'not_released', status: 'draft', basis_date: '2026-12-29' }),
      // A long "Scheduled …" tag on Dec 26: too long to fit after the diamond.
      makeDueDateRow({
        id: 8002,
        basis_date: '2026-12-26',
        planned_start: '2026-11-10T15:00:00Z',
        planned_end: '2026-11-12T22:00:00Z',
      }),
      // Early in the month there is room: the tag follows the diamond.
      makeDueDateRow({ id: 8003, basis_date: '2026-12-03' }),
    ];
    render(
      <MemoryRouter>
        <TimelineView
          data={makeDueDatesResponse(rows, { start: december.start, end: december.end })}
          window={december}
          grouping="none"
          onGroupingChange={() => {}}
        />
      </MemoryRouter>
    );
    const tagOf = (id: number) => within(screen.getByTestId(`timeline-row-${id}`)).getByTestId('timeline-tag');
    expect(tagOf(8001)).toHaveTextContent('Not scheduled');
    expect(tagOf(8001)).toHaveStyle({ right: `${(31 - 28) * DAY_WIDTH + 2}px` });
    expect(tagOf(8001).style.left).toBe('');
    expect(tagOf(8002)).toHaveTextContent('Scheduled Nov 10 – Nov 12');
    expect(tagOf(8002)).toHaveStyle({ right: `${(31 - 25) * DAY_WIDTH + 2}px` });
    expect(tagOf(8003)).toHaveStyle({ left: `${3 * DAY_WIDTH + 2}px` });
  });

  it('places tags so their estimated width stays inside the track', () => {
    const dayCount = 31;
    for (const text of ['Not scheduled', 'Scheduled Nov 10 – Nov 12']) {
      for (let index = 0; index < dayCount; index += 1) {
        const placement = tagPlacement(text, index, dayCount);
        const width = text.length * 6 + 16;
        if ('left' in placement) expect(placement.left + width).toBeLessThanOrEqual(dayCount * DAY_WIDTH);
        else expect(placement.right).toBeGreaterThan(0);
      }
    }
  });

  it('has no sticky header (it could never stick inside a horizontally scrolling box)', () => {
    render(<Harness />);
    expect(screen.getByText('Work order').parentElement?.className).not.toContain('sticky');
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
