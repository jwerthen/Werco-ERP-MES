import React, { useState } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { BoardView } from './BoardView';
import { makeDueDateRow, makeDueDatesResponse } from '../../test-utils/dueDatesFixtures';

function Harness() {
  const [hideComplete, setHideComplete] = useState(true);
  const [onlyAtRisk, setOnlyAtRisk] = useState(false);
  return (
    <MemoryRouter>
      <BoardView
        data={makeDueDatesResponse(undefined, { start: '2026-12-07', end: '2027-01-31' })}
        hideComplete={hideComplete}
        onlyAtRisk={onlyAtRisk}
        onHideCompleteChange={setHideComplete}
        onOnlyAtRiskChange={setOnlyAtRisk}
      />
    </MemoryRouter>
  );
}

const column = (key: string) => screen.getByTestId(`board-column-${key}`);
const cardNumbers = (key: string) =>
  within(column(key))
    .queryAllByTestId('board-card')
    .map(card => within(card).getByRole('link').textContent);
const count = (key: string) => within(column(key)).getByTestId('board-column-count').textContent;

describe('BoardView', () => {
  it('buckets rows into five Monday-start columns with counts and date ranges', () => {
    render(<Harness />);
    expect(screen.getAllByRole('heading', { level: 2 }).map(h => h.textContent)).toEqual([
      'Overdue',
      'This week',
      'Next week',
      'Week after',
      'Later',
    ]);
    expect(within(column('this_week')).getByText('Dec 7 – Dec 13')).toBeInTheDocument();
    expect(within(column('next_week')).getByText('Dec 14 – Dec 20')).toBeInTheDocument();
    expect(within(column('week_after')).getByText('Dec 21 – Dec 27')).toBeInTheDocument();
    expect(within(column('later')).getByText('Dec 28 – Jan 31')).toBeInTheDocument();

    expect(cardNumbers('overdue')).toEqual(['WO-990', 'WO-1001']);
    // Complete is hidden by default; late → at risk → on track → not released.
    expect(cardNumbers('this_week')).toEqual(['WO-1002', 'WO-1003', 'WO-1006', 'WO-1004']);
    expect(cardNumbers('next_week')).toEqual(['WO-1007']);
    expect(cardNumbers('week_after')).toEqual(['WO-1008']);
    expect(cardNumbers('later')).toEqual(['WO-1009']);
    expect(count('overdue')).toBe('2');
    expect(count('this_week')).toBe('4');
  });

  it('shows due text, risk badge, work center and progress on each card', () => {
    render(<Harness />);
    const late = within(column('overdue')).getAllByTestId('board-card')[1];
    expect(within(late).getByText('5 days late')).toBeInTheDocument();
    expect(within(late).getByText('Late')).toBeInTheDocument();
    expect(within(late).getByText('Machining')).toBeInTheDocument();
    expect(within(late).getByText('P-1001 · qty 8')).toBeInTheDocument();
    expect(within(late).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '60');

    const today = within(column('this_week')).getAllByTestId('board-card')[0];
    expect(within(today).getByText('Due today')).toBeInTheDocument();
    expect(within(today).getByText('At risk')).toBeInTheDocument();

    const nextWeek = within(column('next_week')).getByTestId('board-card');
    expect(within(nextWeek).getByText('Wed Dec 16')).toBeInTheDocument();
  });

  it('shows complete work orders when "Hide complete" is cleared', () => {
    render(<Harness />);
    const hide = screen.getByRole('checkbox', { name: 'Hide complete' });
    expect(hide).toBeChecked();
    fireEvent.click(hide);
    expect(cardNumbers('this_week')).toEqual(['WO-1002', 'WO-1003', 'WO-1006', 'WO-1004', 'WO-1005']);
  });

  it('keeps only late or at-risk work with "Only late or at risk"', () => {
    render(<Harness />);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Only late or at risk' }));
    expect(cardNumbers('overdue')).toEqual(['WO-990', 'WO-1001']);
    expect(cardNumbers('this_week')).toEqual(['WO-1002']);
    expect(cardNumbers('next_week')).toEqual([]);
    expect(cardNumbers('week_after')).toEqual(['WO-1008']);
    expect(within(column('next_week')).getByText('None')).toBeInTheDocument();
  });

  it('puts an open carryover that is not late in This week, and only late rows in Overdue', () => {
    const rows = [
      makeDueDateRow({
        id: 501,
        risk: 'not_released',
        status: 'draft',
        basis_date: '2026-11-25',
        is_overdue_carryover: true,
      }),
      makeDueDateRow({ id: 502, risk: 'late', days_late: 9, basis_date: '2026-11-29', is_overdue_carryover: true }),
    ];
    render(
      <MemoryRouter>
        <BoardView
          data={makeDueDatesResponse(rows, { start: '2026-12-07', end: '2027-01-31' })}
          hideComplete
          onlyAtRisk={false}
          onHideCompleteChange={() => {}}
          onOnlyAtRiskChange={() => {}}
        />
      </MemoryRouter>
    );
    expect(cardNumbers('overdue')).toEqual(['WO-502']);
    expect(cardNumbers('this_week')).toEqual(['WO-501']);
    expect(within(column('this_week')).getByText('Wed Nov 25')).toBeInTheDocument();
  });

  it('scrolls sideways on a narrow screen', () => {
    render(<Harness />);
    expect(screen.getByTestId('board-scroll').className).toContain('overflow-x-auto');
  });
});
