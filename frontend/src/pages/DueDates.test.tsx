import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import api from '../services/api';
import DueDates, { dueDatesRequest } from './DueDates';
import { FIXTURE_TODAY, makeDueDatesResponse } from '../test-utils/dueDatesFixtures';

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
