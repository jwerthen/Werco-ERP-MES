import React from 'react';
import { act, fireEvent, render, screen, within, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { ToastProvider } from '../components/ui/Toast';
import { useWebSocket } from '../hooks/useWebSocket';
import api from '../services/api';
import Scheduling from './Scheduling';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: { getWorkCenters: jest.fn(), getSchedulableWorkOrders: jest.fn(), getCapacityHeatmap: jest.fn() },
}));
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: { id: 1, role: 'manager' }, isAuthenticated: true, isLoading: false }) }));
jest.mock('../hooks/useWebSocket', () => ({ useWebSocket: jest.fn() }));
jest.mock('../services/realtime', () => ({ getAccessToken: () => 'test', buildWsUrl: () => 'ws://localhost/test' }));

const mockedApi = api as jest.Mocked<typeof api>;
const jobs = [1, 2, 3, 4].map(id => ({
  id, work_order_id: id, work_order_number: `WO-${id}`, current_operation_id: id * 10,
  current_operation_name: 'Cut', current_operation_number: '10', current_operation_sequence: 10,
  part_number: `PART-${id}`, part_name: 'Bracket', work_center_id: id === 2 ? 8 : 7,
  status: id === 4 ? 'complete' : 'released', operation_status: 'pending', quantity: 10,
  quantity_complete: 0, priority: 5, total_operations: 1, operations_complete: 0,
  remaining_hours: 8, setup_hours: 0, run_hours: 8, scheduled_start: id === 3 ? '2099-01-01' : null,
}));

function renderPage(path = '/scheduling') {
  return render(<MemoryRouter initialEntries={[path]}><ToastProvider><Scheduling /></ToastProvider></MemoryRouter>);
}

beforeEach(() => {
  jest.clearAllMocks();
  window.HTMLElement.prototype.scrollIntoView = jest.fn();
  mockedApi.getWorkCenters.mockResolvedValue([
    { id: 7, code: 'LAS-1', name: 'Laser', capacity_hours_per_day: 8 },
    { id: 8, code: 'BRK-1', name: 'Brake', capacity_hours_per_day: 8 },
  ] as never);
  mockedApi.getSchedulableWorkOrders.mockResolvedValue(jobs as never);
  mockedApi.getCapacityHeatmap.mockResolvedValue({ work_centers: [], overloaded_work_centers: [] } as never);
});

it('shows five compact tiles while the schedule is loading', () => {
  mockedApi.getWorkCenters.mockReturnValue(new Promise(() => undefined));
  renderPage();
  expect(screen.getByRole('status')).toHaveTextContent('Loading production schedule');
  const tiles = screen.getAllByTestId('schedule-stat-skeleton');
  expect(tiles).toHaveLength(5);
  expect(tiles[0]).toHaveClass('rounded-sm', 'border-fd-line', 'bg-fd-panel', 'p-2.5');
  expect(tiles[0]).not.toHaveClass('stat-card');
  expect(document.querySelector('.page-header')).not.toBeInTheDocument();
});

it('offers a primary first-paint path to every unscheduled job and retains accurate KPIs', async () => {
  renderPage('/scheduling?work_center=7');
  const action = await screen.findByRole('button', { name: 'View unscheduled jobs (2)' });
  expect(screen.getByRole('heading', { name: '2 jobs await scheduling' })).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'Production Schedule' })).toHaveClass('text-fd-ink');
  expect(screen.getByRole('button', { name: 'Previous week' })).toHaveClass('rounded-sm', 'text-fd-mute');
  expect(screen.getByRole('button', { name: 'Next week' })).toHaveClass('rounded-sm', 'hover:text-fd-ink');
  const unscheduledStat = screen.getByText('Unscheduled', { selector: 'p' }).closest('.card')!;
  const scheduledStat = screen.getByText('Scheduled', { selector: 'p' }).closest('.card')!;
  const overdueStat = screen.getByText('Overdue', { selector: 'p' }).closest('.card')!;
  const hoursStat = screen.getByText('Hours Remaining', { selector: 'p' }).closest('.card')!;
  expect(within(unscheduledStat as HTMLElement).getByText('2')).toHaveClass('text-fd-amber');
  expect(unscheduledStat.querySelector('svg')).toHaveClass('text-fd-amber');
  expect(within(scheduledStat as HTMLElement).getByText('1')).toBeInTheDocument();
  expect(scheduledStat.querySelector('svg')).toHaveClass('text-fd-mute');
  expect(within(scheduledStat as HTMLElement).getByText('1').className).not.toMatch(/text-fd-(red|amber|green|blue)/);
  expect(within(overdueStat as HTMLElement).getByText('0')).toHaveClass('text-fd-green');
  expect(overdueStat.querySelector('svg')).toHaveClass('text-fd-green');
  expect(hoursStat.querySelector('svg')).toHaveClass('text-fd-mute');

  fireEvent.change(screen.getByRole('textbox', { name: 'Search WO#, part' }), { target: { value: 'missing' } });
  fireEvent.click(action);

  const queue = screen.getByLabelText('Dispatch Queue');
  expect(queue).toHaveFocus();
  expect(queue.scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth', block: 'start' });
  expect(screen.getByLabelText('Show scheduled rows')).not.toBeChecked();
  expect(screen.getByLabelText('Filter by work center')).toHaveValue('');
  expect(screen.getByRole('textbox', { name: 'Search WO#, part' })).toHaveValue('');
  expect(within(queue).getByText('WO-1')).toBeInTheDocument();
  expect(within(queue).getByText('WO-2')).toBeInTheDocument();
  expect(within(queue).queryByText('WO-3')).not.toBeInTheDocument();
  expect(within(queue).queryByText('WO-4')).not.toBeInTheDocument();
  expect(within(unscheduledStat as HTMLElement).getByText('2')).toBeInTheDocument();
  expect(within(scheduledStat as HTMLElement).getByText('1')).toBeInTheDocument();
});

it('does not show the unscheduled callout when all open work has a start date', async () => {
  mockedApi.getSchedulableWorkOrders.mockResolvedValue(jobs.map(job => ({ ...job, scheduled_start: '2099-01-01' })) as never);
  renderPage();
  await screen.findByRole('heading', { name: 'Production Schedule' });
  expect(screen.queryByRole('button', { name: /View unscheduled jobs/ })).not.toBeInTheDocument();
  const unscheduledStat = screen.getByText('Unscheduled', { selector: 'p' }).closest('.card')!;
  const scheduledStat = screen.getByText('Scheduled', { selector: 'p' }).closest('.card')!;
  expect(within(unscheduledStat as HTMLElement).getByText('0')).toHaveClass('text-fd-green');
  expect(unscheduledStat.querySelector('svg')).toHaveClass('text-fd-green');
  expect(scheduledStat.querySelector('svg')).toHaveClass('text-fd-mute');
});


it('opens an initially overloaded capacity panel and respects a later manual collapse on refresh', async () => {
  mockedApi.getCapacityHeatmap.mockResolvedValue({ overloaded_work_centers: [7], work_centers: [{
    work_center_id: 7, work_center_code: 'LAS-1', work_center_name: 'Laser',
    days: [{ date: '2026-09-28', scheduled_hours: 12, capacity_hours: 8, overloaded: true, utilization_pct: 150 }],
  }] } as never);
  renderPage();
  const capacity = await screen.findByRole('button', { name: /Machine Capacity/ });
  expect(capacity).toHaveAttribute('aria-expanded', 'true');
  expect(screen.getByText('1 overloaded day')).toBeInTheDocument();
  const overloadedStat = screen.getByText('Overloaded WCs', { selector: 'p' }).closest('.card')!;
  expect(within(overloadedStat as HTMLElement).getByText('1').className).not.toMatch(/text-fd-(red|amber|green|blue)/);
  expect(overloadedStat.querySelector('svg')).toHaveClass('text-fd-mute');
  fireEvent.click(capacity);
  expect(capacity).toHaveAttribute('aria-expanded', 'false');
  const requests = mockedApi.getCapacityHeatmap.mock.calls.length;
  fireEvent.click(screen.getByRole('button', { name: 'Today' }));
  await waitFor(() => expect(mockedApi.getCapacityHeatmap.mock.calls.length).toBeGreaterThan(requests));
  expect(capacity).toHaveAttribute('aria-expanded', 'false');
});

it('keeps unscheduled and overdue neutral when the schedule has not loaded', async () => {
  mockedApi.getWorkCenters.mockRejectedValue(new Error('down'));
  renderPage();
  expect(await screen.findByText('Could not load scheduling data.')).toBeInTheDocument();
  const unscheduledStat = screen.getByText('Unscheduled', { selector: 'p' }).closest('.card')!;
  const overdueStat = screen.getByText('Overdue', { selector: 'p' }).closest('.card')!;
  expect(within(unscheduledStat as HTMLElement).getByText('—').className).not.toMatch(/text-fd-(red|amber|green)/);
  expect(unscheduledStat.querySelector('svg')).toHaveClass('text-fd-mute');
  expect(within(overdueStat as HTMLElement).getByText('—').className).not.toMatch(/text-fd-(red|amber|green)/);
  expect(overdueStat.querySelector('svg')).toHaveClass('text-fd-mute');

  mockedApi.getWorkCenters.mockReturnValue(new Promise(() => undefined));
  mockedApi.getSchedulableWorkOrders.mockReturnValue(new Promise(() => undefined));
  mockedApi.getCapacityHeatmap.mockReturnValue(new Promise(() => undefined));
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

  expect(screen.getByText('Could not load scheduling data.')).toBeInTheDocument();
  expect(within(unscheduledStat as HTMLElement).getByText('—')).toBeInTheDocument();
  expect(within(unscheduledStat as HTMLElement).queryByText('0')).not.toBeInTheDocument();
  expect(unscheduledStat.querySelector('svg')).toHaveClass('text-fd-mute');
  expect(overdueStat.querySelector('svg')).toHaveClass('text-fd-mute');
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

it('does not let an older schedule load clear a newer failure', async () => {
  renderPage();
  await screen.findByRole('heading', { name: 'Production Schedule' });

  const staleCenters = deferred<unknown>();
  const staleJobs = deferred<unknown>();
  const staleHeatmap = deferred<unknown>();
  mockedApi.getWorkCenters.mockReturnValueOnce(staleCenters.promise as never);
  mockedApi.getSchedulableWorkOrders.mockReturnValueOnce(staleJobs.promise as never);
  mockedApi.getCapacityHeatmap.mockReturnValueOnce(staleHeatmap.promise as never);
  fireEvent.click(screen.getByRole('button', { name: 'Next week' }));

  const failed = deferred<unknown>();
  mockedApi.getWorkCenters.mockReturnValueOnce(failed.promise as never);
  mockedApi.getSchedulableWorkOrders.mockReturnValueOnce(failed.promise as never);
  mockedApi.getCapacityHeatmap.mockReturnValueOnce(failed.promise as never);
  fireEvent.click(screen.getByRole('button', { name: 'Next week' }));
  failed.reject(new Error('down'));

  expect(await screen.findByText('Could not load scheduling data.')).toBeInTheDocument();
  staleCenters.resolve([{ id: 7, code: 'LAS-1', name: 'Laser', capacity_hours_per_day: 8 }]);
  staleJobs.resolve([{ ...jobs[0], work_order_number: 'WO-STALE', status: 'released', scheduled_start: null }]);
  staleHeatmap.resolve({ work_centers: [], overloaded_work_centers: [] });
  await act(async () => {
    await Promise.resolve();
  });

  expect(screen.queryByText('WO-STALE')).not.toBeInTheDocument();
  expect(screen.getByText('Could not load scheduling data.')).toBeInTheDocument();
  const unscheduledStat = screen.getByText('Unscheduled', { selector: 'p' }).closest('.card')!;
  expect(within(unscheduledStat as HTMLElement).getByText('2')).toBeInTheDocument();
});

it('does not let an older schedule failure replace a newer success', async () => {
  renderPage();
  await screen.findByRole('heading', { name: 'Production Schedule' });

  const stale = deferred<never>();
  mockedApi.getWorkCenters.mockReturnValueOnce(stale.promise as never);
  mockedApi.getSchedulableWorkOrders.mockReturnValueOnce(stale.promise as never);
  mockedApi.getCapacityHeatmap.mockReturnValueOnce(stale.promise as never);
  fireEvent.click(screen.getByRole('button', { name: 'Next week' }));

  const freshJob = {
    ...jobs[0],
    id: 99,
    work_order_id: 99,
    work_order_number: 'WO-FRESH',
    status: 'released',
    scheduled_start: null,
  };
  mockedApi.getWorkCenters.mockResolvedValueOnce([
    { id: 7, code: 'LAS-1', name: 'Laser', capacity_hours_per_day: 8 },
  ] as never);
  mockedApi.getSchedulableWorkOrders.mockResolvedValueOnce([freshJob] as never);
  mockedApi.getCapacityHeatmap.mockResolvedValueOnce({ work_centers: [], overloaded_work_centers: [] } as never);
  fireEvent.click(screen.getByRole('button', { name: 'Next week' }));

  expect(await screen.findByText('WO-FRESH')).toBeInTheDocument();
  stale.reject(new Error('late'));
  await act(async () => {
    await Promise.resolve();
  });

  expect(screen.queryByText('Could not load scheduling data.')).not.toBeInTheDocument();
  expect(screen.getByText('WO-FRESH')).toBeInTheDocument();
});

it('applies a successful load of the week still on screen after a newer refresh fails', async () => {
  renderPage();
  await screen.findByRole('heading', { name: 'Production Schedule' });

  const slowCenters = deferred<unknown>();
  const slowJobs = deferred<unknown>();
  const slowHeatmap = deferred<unknown>();
  mockedApi.getWorkCenters.mockReturnValueOnce(slowCenters.promise as never);
  mockedApi.getSchedulableWorkOrders.mockReturnValueOnce(slowJobs.promise as never);
  mockedApi.getCapacityHeatmap.mockReturnValueOnce(slowHeatmap.promise as never);
  fireEvent.click(screen.getByRole('button', { name: 'Today' }));

  const failed = deferred<unknown>();
  mockedApi.getWorkCenters.mockReturnValueOnce(failed.promise as never);
  mockedApi.getSchedulableWorkOrders.mockReturnValueOnce(failed.promise as never);
  mockedApi.getCapacityHeatmap.mockReturnValueOnce(failed.promise as never);
  fireEvent.click(screen.getByRole('button', { name: 'Today' }));
  failed.reject(new Error('down'));

  expect(await screen.findByText('Could not load scheduling data.')).toBeInTheDocument();
  slowCenters.resolve([{ id: 7, code: 'LAS-1', name: 'Laser', capacity_hours_per_day: 8 }]);
  slowJobs.resolve([{ ...jobs[0], work_order_number: 'WO-KEPT', status: 'released', scheduled_start: null }]);
  slowHeatmap.resolve({ work_centers: [], overloaded_work_centers: [] });
  await act(async () => {
    await Promise.resolve();
  });

  expect(screen.getByText('WO-KEPT')).toBeInTheDocument();
  expect(screen.queryByText('Could not load scheduling data.')).not.toBeInTheDocument();
});

it('publishes an in-flight week after a later week succeeded and the return load failed', async () => {
  renderPage();
  await screen.findByRole('heading', { name: 'Production Schedule' });

  const homeCenters = deferred<unknown>();
  const homeJobs = deferred<unknown>();
  const homeHeatmap = deferred<unknown>();
  mockedApi.getWorkCenters.mockReturnValueOnce(homeCenters.promise as never);
  mockedApi.getSchedulableWorkOrders.mockReturnValueOnce(homeJobs.promise as never);
  mockedApi.getCapacityHeatmap.mockReturnValueOnce(homeHeatmap.promise as never);
  fireEvent.click(screen.getByRole('button', { name: 'Today' }));

  mockedApi.getWorkCenters.mockResolvedValueOnce([
    { id: 7, code: 'LAS-1', name: 'Laser', capacity_hours_per_day: 8 },
  ] as never);
  mockedApi.getSchedulableWorkOrders.mockResolvedValueOnce([
    { ...jobs[0], work_order_number: 'WO-OTHER', status: 'released', scheduled_start: null },
  ] as never);
  mockedApi.getCapacityHeatmap.mockResolvedValueOnce({ work_centers: [], overloaded_work_centers: [] } as never);
  fireEvent.click(screen.getByRole('button', { name: 'Next week' }));
  expect(await screen.findByText('WO-OTHER')).toBeInTheDocument();

  const failed = deferred<unknown>();
  mockedApi.getWorkCenters.mockReturnValueOnce(failed.promise as never);
  mockedApi.getSchedulableWorkOrders.mockReturnValueOnce(failed.promise as never);
  mockedApi.getCapacityHeatmap.mockReturnValueOnce(failed.promise as never);
  fireEvent.click(screen.getByRole('button', { name: 'Previous week' }));
  failed.reject(new Error('down'));
  expect(await screen.findByText('Could not load scheduling data.')).toBeInTheDocument();

  homeCenters.resolve([{ id: 7, code: 'LAS-1', name: 'Laser', capacity_hours_per_day: 8 }]);
  homeJobs.resolve([{ ...jobs[0], work_order_number: 'WO-HOME', status: 'released', scheduled_start: null }]);
  homeHeatmap.resolve({ work_centers: [], overloaded_work_centers: [] });
  await act(async () => {
    await Promise.resolve();
  });

  expect(screen.getByText('WO-HOME')).toBeInTheDocument();
  expect(screen.queryByText('WO-OTHER')).not.toBeInTheDocument();
  expect(screen.queryByText('Could not load scheduling data.')).not.toBeInTheDocument();
});

it('does not let an older success replace a newer load of the same week', async () => {
  renderPage();
  await screen.findByRole('heading', { name: 'Production Schedule' });

  const slowCenters = deferred<unknown>();
  const slowJobs = deferred<unknown>();
  const slowHeatmap = deferred<unknown>();
  mockedApi.getWorkCenters.mockReturnValueOnce(slowCenters.promise as never);
  mockedApi.getSchedulableWorkOrders.mockReturnValueOnce(slowJobs.promise as never);
  mockedApi.getCapacityHeatmap.mockReturnValueOnce(slowHeatmap.promise as never);
  fireEvent.click(screen.getByRole('button', { name: 'Today' }));

  mockedApi.getWorkCenters.mockResolvedValueOnce([
    { id: 7, code: 'LAS-1', name: 'Laser', capacity_hours_per_day: 8 },
  ] as never);
  mockedApi.getSchedulableWorkOrders.mockResolvedValueOnce([
    { ...jobs[0], work_order_number: 'WO-NEW', status: 'released', scheduled_start: null },
  ] as never);
  mockedApi.getCapacityHeatmap.mockResolvedValueOnce({ work_centers: [], overloaded_work_centers: [] } as never);
  fireEvent.click(screen.getByRole('button', { name: 'Today' }));
  expect(await screen.findByText('WO-NEW')).toBeInTheDocument();

  slowCenters.resolve([{ id: 7, code: 'LAS-1', name: 'Laser', capacity_hours_per_day: 8 }]);
  slowJobs.resolve([{ ...jobs[0], work_order_number: 'WO-OLD', status: 'released', scheduled_start: null }]);
  slowHeatmap.resolve({ work_centers: [], overloaded_work_centers: [] });
  await act(async () => {
    await Promise.resolve();
  });

  expect(screen.queryByText('WO-OLD')).not.toBeInTheDocument();
  expect(screen.getByText('WO-NEW')).toBeInTheDocument();
});

it('cancels a realtime refresh captured for the previous week', async () => {
  renderPage();
  await screen.findByRole('heading', { name: 'Production Schedule' });
  const onMessage = (useWebSocket as jest.Mock).mock.lastCall?.[0]?.onMessage as (message: { type: string }) => void;
  expect(onMessage).toEqual(expect.any(Function));

  jest.useFakeTimers();
  try {
    onMessage({ type: 'work_order_update' });
    mockedApi.getWorkCenters.mockResolvedValueOnce([
      { id: 7, code: 'LAS-1', name: 'Laser', capacity_hours_per_day: 8 },
    ] as never);
    mockedApi.getSchedulableWorkOrders.mockResolvedValueOnce([
      { ...jobs[0], work_order_number: 'WO-NEXT', status: 'released', scheduled_start: null },
    ] as never);
    mockedApi.getCapacityHeatmap.mockResolvedValueOnce({ work_centers: [], overloaded_work_centers: [] } as never);
    fireEvent.click(screen.getByRole('button', { name: 'Next week' }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByText('WO-NEXT')).toBeInTheDocument();
    const calls = mockedApi.getSchedulableWorkOrders.mock.calls.length;
    await act(async () => {
      jest.advanceTimersByTime(1000);
    });
    expect(mockedApi.getSchedulableWorkOrders).toHaveBeenCalledTimes(calls);
    expect(screen.getByText('WO-NEXT')).toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});

it('leaves capacity collapsed when initial data has no overload', async () => {
  renderPage();
  expect(await screen.findByRole('button', { name: /Machine Capacity/ })).toHaveAttribute('aria-expanded', 'false');
});
