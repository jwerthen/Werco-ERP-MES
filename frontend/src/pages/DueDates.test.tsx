import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import api from '../services/api';
import DueDates, { dueDatesRequest } from './DueDates';
import { FIXTURE_TODAY, makeDueDateRow, makeDueDatesResponse } from '../test-utils/dueDatesFixtures';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: { getWorkOrderDueDates: jest.fn() },
}));

// Pin the browser's idea of "today" (the month default and the board's fetch
// window) so the tests do not depend on the clock.
jest.mock('../utils/centralTime', () => ({
  ...jest.requireActual('../utils/centralTime'),
  getCentralTodayISODate: () => '2026-12-08',
}));

const mockedApi = api as jest.Mocked<typeof api>;

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="location">{location.search}</output>;
}

function renderPage(entry = '/due-dates?month=2026-12') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route
          path="/due-dates"
          element={
            <>
              <DueDates />
              <LocationProbe />
            </>
          }
        />
      </Routes>
    </MemoryRouter>
  );
}

const lastParams = () => mockedApi.getWorkOrderDueDates.mock.calls.at(-1)?.[0];
const search = () => new URLSearchParams(screen.getByTestId('location').textContent ?? '');

beforeEach(() => {
  mockedApi.getWorkOrderDueDates.mockReset();
  mockedApi.getWorkOrderDueDates.mockResolvedValue(makeDueDatesResponse());
});

describe('dueDatesRequest', () => {
  it('asks each view for its own window', () => {
    expect(dueDatesRequest('calendar', '2026-12', FIXTURE_TODAY, 'promise', '')).toEqual({
      start: '2026-11-29',
      end: '2027-01-02',
      basis: 'promise',
      include_overdue: true,
      include_complete: true,
    });
    expect(dueDatesRequest('timeline', '2026-12', FIXTURE_TODAY, 'due', 'Acme')).toEqual({
      start: '2026-12-01',
      end: '2026-12-31',
      basis: 'due',
      include_overdue: false,
      include_complete: true,
      customer: 'Acme',
    });
    expect(dueDatesRequest('board', '2026-03', FIXTURE_TODAY, 'ship', '')).toMatchObject({
      start: '2026-12-07',
      end: '2027-01-31',
      basis: 'ship',
      include_overdue: true,
    });
  });
});

describe('DueDates page', () => {
  it('opens on the calendar for the month in the URL and fetches the visible grid', async () => {
    renderPage();
    expect(screen.getByRole('heading', { level: 1, name: 'Due Dates' })).toBeInTheDocument();
    expect(screen.getByTestId('due-dates-loading')).toBeInTheDocument();
    expect(await screen.findByTestId(`day-${FIXTURE_TODAY}`)).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Calendar' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('heading', { name: 'December 2026' })).toBeInTheDocument();
    expect(lastParams()).toEqual({
      start: '2026-11-29',
      end: '2027-01-02',
      basis: 'promise',
      include_overdue: true,
      include_complete: true,
    });
    expect(mockedApi.getWorkOrderDueDates.mock.calls[0][1]).toBeInstanceOf(AbortSignal);
  });

  it('moves the month with prev / next / Today and keeps it in the URL', async () => {
    renderPage();
    await screen.findByTestId(`day-${FIXTURE_TODAY}`);
    fireEvent.click(screen.getByRole('button', { name: 'Next month' }));
    expect(search().get('month')).toBe('2027-01');
    await waitFor(() => expect(lastParams()).toMatchObject({ start: '2026-12-27', end: '2027-02-06' }));

    fireEvent.click(screen.getByRole('button', { name: 'Previous month' }));
    fireEvent.click(screen.getByRole('button', { name: 'Previous month' }));
    expect(search().get('month')).toBe('2026-11');

    fireEvent.click(screen.getByRole('button', { name: 'Today' }));
    expect(search().get('month')).toBeNull();
    expect(await screen.findByRole('heading', { name: 'December 2026' })).toBeInTheDocument();
  });

  it('keeps the selected day in the URL', async () => {
    renderPage();
    fireEvent.click(await screen.findByTestId('day-2026-12-03'));
    expect(search().get('day')).toBe('2026-12-03');
    expect(screen.getByRole('heading', { name: 'Thursday, December 3, 2026' })).toBeInTheDocument();
  });

  it('switches tabs through ?view= and refetches for each view', async () => {
    renderPage();
    await screen.findByTestId(`day-${FIXTURE_TODAY}`);

    fireEvent.click(screen.getByRole('tab', { name: 'Timeline' }));
    expect(search().get('view')).toBe('timeline');
    expect(await screen.findByTestId('timeline-row-1002')).toBeInTheDocument();
    expect(lastParams()).toMatchObject({ start: '2026-12-01', end: '2026-12-31', include_overdue: false });
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', 'due-dates-panel-timeline-tab');

    fireEvent.click(screen.getByRole('tab', { name: 'Due board' }));
    expect(search().get('view')).toBe('board');
    expect(await screen.findByTestId('board-column-overdue')).toBeInTheDocument();
    expect(lastParams()).toMatchObject({ start: '2026-12-07', end: '2027-01-31', include_overdue: true });
    expect(screen.queryByRole('button', { name: 'Next month' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: 'Calendar' }));
    expect(search().get('view')).toBeNull();
    expect(await screen.findByTestId(`day-${FIXTURE_TODAY}`)).toBeInTheDocument();
  });

  it('opens straight onto the view named in the URL and persists board filters', async () => {
    renderPage('/due-dates?view=board');
    expect(await screen.findByTestId('board-column-overdue')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Hide complete' }));
    expect(search().get('complete')).toBe('show');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Only late or at risk' }));
    expect(search().get('only')).toBe('risk');
  });

  it('changes the date basis', async () => {
    renderPage();
    await screen.findByTestId(`day-${FIXTURE_TODAY}`);
    const group = screen.getByRole('group', { name: 'Date basis' });
    expect(within(group).getByRole('button', { name: 'Promise date' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(within(group).getByRole('button', { name: 'Must ship by' }));
    expect(search().get('basis')).toBe('ship');
    await waitFor(() => expect(lastParams()).toMatchObject({ basis: 'ship' }));
    expect(within(group).getByRole('button', { name: 'Must ship by' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('filters by a customer taken from the returned rows', async () => {
    renderPage();
    await screen.findByTestId(`day-${FIXTURE_TODAY}`);
    const select = screen.getByLabelText('Customer');
    await waitFor(() =>
      expect(
        within(select)
          .getAllByRole('option')
          .map(option => option.textContent)
      ).toEqual(['All customers', 'Acme Aerospace', 'Bolt Industries'])
    );
    fireEvent.change(select, { target: { value: 'Bolt Industries' } });
    expect(search().get('customer')).toBe('Bolt Industries');
    await waitFor(() => expect(lastParams()).toMatchObject({ customer: 'Bolt Industries' }));
    // The filtered response still offers every customer seen this visit.
    expect(within(screen.getByLabelText('Customer')).getAllByRole('option')).toHaveLength(3);
  });

  it('shows an error with Retry, and Retry re-reads', async () => {
    mockedApi.getWorkOrderDueDates.mockRejectedValueOnce({ response: { data: { detail: 'Date range too long' } } });
    renderPage();
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText("Couldn't load due dates")).toBeInTheDocument();
    expect(within(alert).getByText('Date range too long')).toBeInTheDocument();
    fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }));
    expect(await screen.findByTestId(`day-${FIXTURE_TODAY}`)).toBeInTheDocument();
    expect(mockedApi.getWorkOrderDueDates).toHaveBeenCalledTimes(2);
  });

  it('shows the empty state when no rows come back', async () => {
    mockedApi.getWorkOrderDueDates.mockResolvedValue(makeDueDatesResponse([]));
    renderPage();
    expect(await screen.findByTestId('empty-state')).toHaveTextContent('No work orders in this range');
  });

  it('says so when the server truncated the result', async () => {
    mockedApi.getWorkOrderDueDates.mockResolvedValue(makeDueDatesResponse(undefined, { truncated: true }));
    renderPage();
    expect(await screen.findByText(/Not every work order is shown/)).toBeInTheDocument();
  });
});

describe('DueDates page — URL state round trips', () => {
  const boardCards = (key: string) =>
    within(screen.getByTestId(`board-column-${key}`))
      .queryAllByTestId('board-card')
      .map(card => within(card).getByRole('link').textContent);

  it('opens with a customer from the URL (trimmed), even one no row names, and clears it with "All customers"', async () => {
    mockedApi.getWorkOrderDueDates.mockResolvedValue(makeDueDatesResponse([]));
    renderPage('/due-dates?month=2026-12&customer=%20%20Zenith%20Tool%20');

    // The server is asked for the trimmed name, and the empty state names it.
    expect(await screen.findByTestId('empty-state')).toHaveTextContent(
      'Nothing for Zenith Tool has a promise date here.'
    );
    expect(lastParams()).toEqual({
      start: '2026-11-29',
      end: '2027-01-02',
      basis: 'promise',
      include_overdue: true,
      include_complete: true,
      customer: 'Zenith Tool',
    });
    // The select shows the URL's customer although no returned row carries it.
    const select = screen.getByLabelText('Customer') as HTMLSelectElement;
    expect(select.value).toBe('Zenith Tool');
    expect(within(select).getByRole('option', { name: 'Zenith Tool' })).toBeInTheDocument();

    fireEvent.change(select, { target: { value: '' } });
    expect(search().has('customer')).toBe(false);
    await waitFor(() => expect(lastParams()).not.toHaveProperty('customer'));
    // The rest of the URL survives the change.
    expect(search().get('month')).toBe('2026-12');
  });

  it('selects the listed customer when the URL value differs only in case or surrounding spaces', async () => {
    renderPage('/due-dates?month=2026-12&customer=%20bolt%20INDUSTRIES%20');
    await screen.findByTestId(`day-${FIXTURE_TODAY}`);
    expect(lastParams()).toMatchObject({ customer: 'bolt INDUSTRIES' });
    const select = screen.getByLabelText('Customer') as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe('Bolt Industries'));
    // No second, differently-cased entry for the same customer.
    expect(
      within(select)
        .getAllByRole('option')
        .map(option => option.textContent)
    ).toEqual(['All customers', 'Acme Aerospace', 'Bolt Industries']);
  });

  it('ignores a ?day= that is not on the visible grid', async () => {
    renderPage('/due-dates?month=2026-12&day=2027-03-04');
    await screen.findByTestId(`day-${FIXTURE_TODAY}`);
    // Falls back to today, which is on the December grid.
    expect(screen.getByRole('heading', { name: 'Tuesday, December 8, 2026' })).toBeInTheDocument();
    expect(screen.getByTestId(`day-${FIXTURE_TODAY}`)).toHaveAttribute('aria-pressed', 'true');
  });

  it('selects no day when both ?day= and today are off the visible grid', async () => {
    mockedApi.getWorkOrderDueDates.mockResolvedValue(
      makeDueDatesResponse([makeDueDateRow({ id: 4001, basis_date: '2027-02-10' })], {
        start: '2027-01-31',
        end: '2027-03-06',
      })
    );
    renderPage('/due-dates?month=2027-02&day=2026-12-03');
    await screen.findByTestId('day-2027-02-10');
    expect(screen.getByRole('heading', { name: 'Select a day' })).toBeInTheDocument();
  });

  it("builds the board's window from the server's today, so the window and the columns agree", async () => {
    // The browser thinks it is Tue Dec 8 (week of Mon Dec 7); the server is already
    // in the next week (Mon Dec 14).
    mockedApi.getWorkOrderDueDates.mockResolvedValue(
      makeDueDatesResponse([makeDueDateRow({ id: 5001, basis_date: '2026-12-16' })], {
        today: '2026-12-14',
        start: '2026-12-14',
        end: '2027-02-07',
      })
    );
    renderPage('/due-dates?view=board');
    await waitFor(() => expect(mockedApi.getWorkOrderDueDates).toHaveBeenCalledTimes(2));
    expect(mockedApi.getWorkOrderDueDates.mock.calls[0][0]).toMatchObject({ start: '2026-12-07', end: '2027-01-31' });
    expect(lastParams()).toMatchObject({ start: '2026-12-14', end: '2027-02-07' });
    expect(await screen.findByText('Weeks from Dec 14 – Feb 7')).toBeInTheDocument();
    expect(within(screen.getByTestId('board-column-this_week')).getByText('Dec 14 – Dec 20')).toBeInTheDocument();
    expect(boardCards('this_week')).toEqual(['WO-5001']);
    // Stable: the corrected window does not trigger a third read.
    expect(mockedApi.getWorkOrderDueDates).toHaveBeenCalledTimes(2);
  });

  it('falls back to the defaults for an unknown view, basis or month in the URL', async () => {
    renderPage('/due-dates?view=gantt&basis=ordered&month=2026-13');
    expect(await screen.findByTestId(`day-${FIXTURE_TODAY}`)).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Calendar' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('heading', { name: 'December 2026' })).toBeInTheDocument();
    expect(lastParams()).toMatchObject({ start: '2026-11-29', end: '2027-01-02', basis: 'promise' });
  });

  it('choosing "Promise date" again drops basis from the URL', async () => {
    renderPage('/due-dates?month=2026-12&basis=due');
    await screen.findByTestId(`day-${FIXTURE_TODAY}`);
    expect(lastParams()).toMatchObject({ basis: 'due' });
    fireEvent.click(
      within(screen.getByRole('group', { name: 'Date basis' })).getByRole('button', { name: 'Promise date' })
    );
    expect(search().has('basis')).toBe(false);
    await waitFor(() => expect(lastParams()).toMatchObject({ basis: 'promise' }));
  });

  it('restores the board\'s "Only late or at risk" filter from the URL', async () => {
    renderPage('/due-dates?view=board&only=risk');
    await screen.findByTestId('board-column-overdue');
    expect(screen.getByRole('checkbox', { name: 'Only late or at risk' })).toBeChecked();
    expect(boardCards('overdue')).toEqual(['WO-990', 'WO-1001']);
    expect(boardCards('this_week')).toEqual(['WO-1002']);
    expect(boardCards('next_week')).toEqual([]);

    fireEvent.click(screen.getByRole('checkbox', { name: 'Only late or at risk' }));
    expect(search().has('only')).toBe(false);
    expect(boardCards('this_week')).toEqual(['WO-1002', 'WO-1003', 'WO-1006', 'WO-1004']);
  });

  it('restores "show complete" on the board from the URL', async () => {
    renderPage('/due-dates?view=board&complete=show');
    await screen.findByTestId('board-column-overdue');
    expect(screen.getByRole('checkbox', { name: 'Hide complete' })).not.toBeChecked();
    expect(boardCards('this_week')).toContain('WO-1005');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Hide complete' }));
    expect(search().has('complete')).toBe(false);
    expect(boardCards('this_week')).not.toContain('WO-1005');
  });

  it("restores the timeline's group=none from the URL and drops it when regrouping by customer", async () => {
    renderPage('/due-dates?view=timeline&month=2026-12&group=none');
    await screen.findByTestId('timeline-row-1002');
    expect(screen.getByRole('button', { name: 'None' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('group', { name: 'Work orders' })).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'Acme Aerospace' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Customer' }));
    expect(search().has('group')).toBe(false);
    expect(screen.getByRole('group', { name: 'Acme Aerospace' })).toBeInTheDocument();
    // Regrouping is client-side: it does not refetch.
    expect(mockedApi.getWorkOrderDueDates).toHaveBeenCalledTimes(1);
  });
});

describe('DueDates page — superseded reads', () => {
  function deferred<T>() {
    let resolve!: (value: T) => void;
    const promise = new Promise<T>(res => {
      resolve = res;
    });
    return { promise, resolve };
  }

  it('aborts the older read and never lets its late answer replace the newer one', async () => {
    const december = deferred<ReturnType<typeof makeDueDatesResponse>>();
    const january = deferred<ReturnType<typeof makeDueDatesResponse>>();
    mockedApi.getWorkOrderDueDates
      .mockImplementationOnce(() => december.promise)
      .mockImplementationOnce(() => january.promise);

    renderPage();
    expect(screen.getByTestId('due-dates-loading')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Next month' }));
    await waitFor(() => expect(mockedApi.getWorkOrderDueDates).toHaveBeenCalledTimes(2));
    const firstSignal = mockedApi.getWorkOrderDueDates.mock.calls[0][1] as AbortSignal;
    expect(firstSignal.aborted).toBe(true);

    // Dec 28 sits in BOTH month grids, so a stale December row would be visible on January's.
    const janRow = makeDueDateRow({ id: 3001, basis_date: '2027-01-05' });
    const staleRow = makeDueDateRow({ id: 2001, basis_date: '2026-12-28' });
    await act(async () => {
      january.resolve(makeDueDatesResponse([janRow]));
    });
    expect(within(screen.getByTestId('day-2027-01-05')).getByText(/WO-3001/)).toBeInTheDocument();

    await act(async () => {
      december.resolve(makeDueDatesResponse([staleRow]));
    });
    expect(screen.queryByText(/WO-2001/)).not.toBeInTheDocument();
    expect(within(screen.getByTestId('day-2027-01-05')).getByText(/WO-3001/)).toBeInTheDocument();
  });
});
