/**
 * Dashboard sections on their own: the machine-state precedence, the late-jobs filter /
 * order / cap and its "waiting on" join, and each section's loading / empty / forbidden /
 * failed states rendering inside the section.
 */
import React from 'react';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes } from 'react-router-dom';
import { readySource, renderWithDashboardContext } from '../../../test-utils/dashboardWidgets';
import api from '../../../services/api';
import type { DashboardData } from '../../../types';
import type { ActiveDowntimeEvent, CapacityHeatmapResponse } from '../../../types/dashboardWidgetData';
import type { WallboardResponse } from '../../../types/wallboard';
import type { WorkOrderDueDateRow, WorkOrderDueDatesResponse } from '../../../types/workOrderDueDates';
import { EMPTY_SOURCE_STATE } from '../widgetTypes';
import { LATE_JOBS_ROW_LIMIT, LateJobsPanel } from './LateJobsPanel';
import { MachineLoadPanel } from './MachineLoadPanel';
import { MachineStatusPanel } from './MachineStatusPanel';

jest.mock('../../../services/api', () => ({
  __esModule: true,
  default: { fetchLaserNestDocument: jest.fn() },
}));

jest.mock('../../ui/InlinePdfViewer', () => ({
  __esModule: true,
  default: ({ url, title }: { url: string; title: string }) => (
    <div data-testid="inline-pdf-viewer" data-pdf-url={url} aria-label={title} />
  ),
}));

const mockApi = api as jest.Mocked<typeof api>;
import { TodaysOutputPanel } from './TodaysOutputPanel';

const center = (id: number, name: string, overrides: Partial<DashboardData['work_centers'][number]> = {}) => ({
  id,
  code: `WC-${id}`,
  name,
  type: 'machining',
  status: 'available',
  active_operations: 0,
  queued_operations: 2,
  active_people_count: 0,
  active_people: [],
  ...overrides,
});

const heartbeat = (overrides: Partial<DashboardData> = {}): DashboardData => ({
  summary: {
    active_work_orders: 0,
    due_today: 0,
    overdue: 0,
    signed_in_users: 0,
    checked_in_users: 0,
    idle_signed_in_users: 0,
    completed_today: 0,
  },
  work_centers: [center(1, 'Mill 1'), center(2, 'Lathe 1'), center(3, 'Saw 1'), center(4, 'Weld 1')],
  signed_in_users: [],
  active_assignments: [
    {
      time_entry_id: 1,
      clock_in: '2026-11-11T14:00:00Z',
      entry_type: 'run',
      user: { id: 5, employee_id: 'E5', name: 'Sam Ortiz Vega', role: 'operator', department: 'Production' },
      work_order: {
        id: 77,
        work_order_number: 'WO-77',
        status: 'in_progress',
        part_number: 'P-77',
        part_name: undefined,
        priority: 3,
        due_date: undefined,
        quantity_ordered: 10,
        quantity_complete: 0,
      },
      operation: {
        id: 9,
        operation_number: '10',
        name: 'Turn',
        status: 'in_progress',
        sequence: 1,
        quantity_complete: 4,
      },
      work_center: { id: 2, code: 'WC-2', name: 'Lathe 1', status: 'in_use', type: 'lathe' },
    },
  ],
  recent_completions: [],
  ...overrides,
});

const downtimeEvent = (workCenterId: number): ActiveDowntimeEvent => ({
  id: 1,
  work_center_id: workCenterId,
  work_order_id: null,
  start_time: '2026-11-11T14:15:00Z',
  end_time: null,
  duration_minutes: null,
  category: 'breakdown',
  planned_type: 'unplanned',
  reason_code: null,
  description: null,
  resolution: null,
  reported_by: 1,
  resolved_by: null,
  created_at: null,
  updated_at: null,
  work_center: { id: workCenterId, code: `WC-${workCenterId}`, name: 'Mill 1' },
  reporter: null,
  resolver: null,
  work_order: null,
});

const wallboard = (overrides: Partial<WallboardResponse> = {}): WallboardResponse => ({
  work_centers: [
    {
      id: 3,
      code: 'WC-3',
      name: 'Saw 1',
      status: null,
      active_jobs: [],
      queued_count: 1,
      blocked_count: 2,
      down: null,
    },
  ],
  late_wos: [],
  blocked_wos: [],
  generated_at: '2026-11-11T15:00:00Z',
  ...overrides,
});

describe('MachineStatusPanel', () => {
  beforeEach(() => {
    mockApi.fetchLaserNestDocument.mockReset();
  });

  it('classifies down before running before blocked before idle', () => {
    renderWithDashboardContext(<MachineStatusPanel data={heartbeat()} />, {
      sources: { downtime: readySource([downtimeEvent(1)]), wallboard: readySource(wallboard()) },
    });
    const machines = screen.getByRole('list', { name: 'Machines' });
    const tileFor = (name: string) => within(machines).getByRole('link', { name }).closest('li') as HTMLElement;
    expect(tileFor('Mill 1')).toHaveTextContent('Down');
    expect(tileFor('Mill 1')).toHaveTextContent('Breakdown · 45m · 2 queued');
    expect(tileFor('Lathe 1')).toHaveTextContent('Running');
    expect(tileFor('Lathe 1')).toHaveTextContent('WO-77 · Sam V.');
    expect(tileFor('Lathe 1')).toHaveTextContent('4/10');
    expect(tileFor('Saw 1')).toHaveTextContent('Blocked');
    expect(tileFor('Saw 1')).toHaveTextContent('2 open blockers · 2 queued');
    expect(tileFor('Weld 1')).toHaveTextContent('Idle');
    const legend = screen.getByRole('list', { name: 'Machine status legend' });
    expect(legend).toHaveTextContent('Running 1');
    expect(legend).toHaveTextContent('Down 1');
    expect(legend).toHaveTextContent('Blocked 1');
    expect(legend).toHaveTextContent('Idle 1');
  });

  it('names a checked-in laser nest, including a second nest, and leaves a Turn tile unlabeled', () => {
    const base = heartbeat().active_assignments[0];
    const laserCenter = { id: 1, code: 'LSR-1', name: 'Laser 1', status: 'in_use', type: 'laser' };
    const brakeCenter = { id: 2, code: 'BRK-1', name: 'Brake 1', status: 'in_use', type: 'press_brake' };
    renderWithDashboardContext(
      <MachineStatusPanel
        data={heartbeat({
          work_centers: [
            center(1, 'Laser 1', { type: 'laser', active_operations: 2, active_people_count: 5, queued_operations: 1 }),
            center(2, 'Brake 1', {
              type: 'press_brake',
              active_operations: 1,
              active_people_count: 1,
              queued_operations: 0,
            }),
          ],
          active_assignments: [
            {
              ...base,
              time_entry_id: 11,
              user: { ...base.user, display_name: 'Pat A.', name: 'Pat Alvarez' },
              work_order: { ...base.work_order, id: 501, work_order_number: 'WO-501', quantity_ordered: 18 },
              work_center: laserCenter,
              operation: {
                id: 901,
                operation_number: 'Nest 1',
                name: 'Laser Cut - Bracket sheet',
                status: 'in_progress',
                sequence: 10,
                quantity_ordered: 2,
                quantity_complete: 0,
                laser_nest: {
                  id: 41,
                  nest_name: 'Bracket sheet',
                  cnc_number: '4101',
                  cnc_file_name: '4101.nc',
                  revision: 'B',
                },
              },
            },
            {
              ...base,
              time_entry_id: 12,
              user: { ...base.user, id: 6, display_name: 'Sam O.', name: 'Sam Ortiz' },
              work_order: { ...base.work_order, id: 501, work_order_number: 'WO-501' },
              work_center: laserCenter,
              operation: {
                id: 902,
                name: 'Laser Cut - 4102',
                status: 'in_progress',
                quantity_ordered: 4,
                quantity_complete: 1,
                laser_nest: {
                  id: 42,
                  nest_name: '4102',
                  cnc_number: '4102',
                  cnc_file_name: '4102.nc',
                  revision: 'A',
                },
              },
            },
            {
              ...base,
              time_entry_id: 14,
              user: { ...base.user, id: 9, display_name: 'Max R.', name: 'Max Reed' },
              work_order: { ...base.work_order, id: 501, work_order_number: 'WO-501' },
              work_center: laserCenter,
              operation: {
                id: 904,
                name: 'Laser Cut - 4102',
                status: 'in_progress',
                quantity_ordered: 4,
                quantity_complete: 1,
                laser_nest: {
                  id: 42,
                  nest_name: '4102',
                  cnc_number: '4102',
                  cnc_file_name: '4102.nc',
                  revision: 'A',
                },
              },
            },
            {
              ...base,
              time_entry_id: 15,
              user: { ...base.user, id: 10, display_name: 'Ada K.', name: 'Ada Kim' },
              work_order: { ...base.work_order, id: 501, work_order_number: 'WO-501' },
              work_center: laserCenter,
              operation: {
                id: 905,
                name: 'Laser Cut - Bracket sheet',
                status: 'in_progress',
                quantity_ordered: 2,
                quantity_complete: 0,
                laser_nest: {
                  id: 41,
                  nest_name: 'Bracket sheet',
                  cnc_number: '4101',
                  cnc_file_name: '4101.nc',
                  revision: 'B',
                },
              },
            },
            {
              ...base,
              time_entry_id: 13,
              user: { ...base.user, id: 8, display_name: 'Jo P.', name: 'Jo Park' },
              work_order: { ...base.work_order, id: 501, work_order_number: 'WO-501' },
              work_center: laserCenter,
              operation: {
                id: 903,
                name: 'Deburr',
                status: 'in_progress',
                quantity_ordered: 2,
                quantity_complete: 0,
                laser_nest: null,
              },
            },
            {
              ...base,
              time_entry_id: 21,
              user: { ...base.user, id: 7, display_name: 'Riley C.', name: 'Riley Chen' },
              work_order: { ...base.work_order, id: 220, work_order_number: 'WO-220', quantity_ordered: 10 },
              work_center: brakeCenter,
              operation: {
                id: 330,
                operation_number: '20',
                name: 'Turn',
                status: 'in_progress',
                quantity_ordered: 10,
                quantity_complete: 4,
                laser_nest: null,
              },
            },
          ],
        })}
      />
    );

    const machines = screen.getByRole('list', { name: 'Machines' });
    const tileFor = (name: string) => within(machines).getByRole('link', { name }).closest('li') as HTMLElement;
    const laser = tileFor('Laser 1');
    const brake = tileFor('Brake 1');
    const nestLine = 'CNC# 4101 · Rev B · Bracket sheet · CNC# 4102';

    expect(laser).toHaveTextContent('WO-501 · Pat A. +2');
    const nestLineEl = within(laser).getByText((_, node) => node?.tagName === 'P' && node.textContent === nestLine);
    expect(nestLineEl).toBeInTheDocument();
    expect(nestLineEl).not.toHaveClass('truncate');
    expect(
      within(laser)
        .getByText(/WO-501/)
        .closest('p')
    ).toHaveClass('truncate');
    expect(
      within(laser)
        .getByText(/WO-501/)
        .closest('p')
    ).not.toHaveTextContent('CNC#');
    expect(laser).toHaveTextContent('0/2');
    expect(brake).toHaveTextContent('WO-220 · Riley C.');
    expect(brake).toHaveTextContent('4/10');
    expect(brake).not.toHaveTextContent('CNC#');
    expect(brake).not.toHaveTextContent('Turn');
  });

  it('opens the clicked nest PDF from its CNC number and loads nothing before that click', async () => {
    mockApi.fetchLaserNestDocument.mockResolvedValue('blob:nest-4102');
    const base = heartbeat().active_assignments[0];
    const laserCenter = { id: 1, code: 'LSR-1', name: 'Laser 1', status: 'in_use', type: 'laser' };
    renderWithDashboardContext(
      <MachineStatusPanel
        data={heartbeat({
          work_centers: [center(1, 'Laser 1', { type: 'laser', active_operations: 2, active_people_count: 2 })],
          active_assignments: [
            {
              ...base,
              time_entry_id: 11,
              user: { ...base.user, display_name: 'Pat A.', name: 'Pat Alvarez' },
              work_order: { ...base.work_order, id: 501, work_order_number: 'WO-501', quantity_ordered: 18 },
              work_center: laserCenter,
              operation: {
                id: 901,
                name: 'Laser Cut - Bracket sheet',
                status: 'in_progress',
                quantity_ordered: 2,
                quantity_complete: 0,
                laser_nest: {
                  id: 41,
                  nest_name: 'Bracket sheet',
                  cnc_number: '4101',
                  cnc_file_name: '4101.nc',
                  revision: 'B',
                },
              },
            },
            {
              ...base,
              time_entry_id: 12,
              user: { ...base.user, id: 6, display_name: 'Sam O.', name: 'Sam Ortiz' },
              work_order: { ...base.work_order, id: 501, work_order_number: 'WO-501' },
              work_center: laserCenter,
              operation: {
                id: 902,
                name: 'Laser Cut - 4102',
                status: 'in_progress',
                quantity_ordered: 4,
                quantity_complete: 1,
                laser_nest: {
                  id: 42,
                  nest_name: '4102',
                  cnc_number: '4102',
                  cnc_file_name: '4102.nc',
                  revision: 'A',
                },
              },
            },
          ],
        })}
      />
    );

    expect(mockApi.fetchLaserNestDocument).not.toHaveBeenCalled();
    const second = screen.getByRole('button', { name: 'Open nest PDF for CNC# 4102' });
    // The machine name is a stretched link over the tile. The CNC button sits above it
    // (relative z-10) so this click opens the PDF and leaves the tile's links in place.
    // The hit area stays on the button box: an expanded overlay would cover the
    // work-order link and a wrapped CNC button on the previous line.
    expect(second).toHaveClass('relative', 'z-10', 'max-w-full', 'break-words');
    expect(second.className).not.toMatch(/after:-inset/);
    fireEvent.click(second);

    const dialog = await screen.findByRole('dialog', { name: 'Preview CNC# 4102' });
    await waitFor(() => expect(mockApi.fetchLaserNestDocument).toHaveBeenCalledWith(42));
    expect(mockApi.fetchLaserNestDocument).toHaveBeenCalledTimes(1);
    expect(mockApi.fetchLaserNestDocument).not.toHaveBeenCalledWith(41);
    expect(screen.getByRole('link', { name: 'Laser 1' })).toHaveAttribute('href', '/dispatch?view=machines&machine=1');
    expect(screen.getByRole('link', { name: 'WO-501' })).toHaveAttribute('href', '/work-orders/501');
    expect(await within(dialog).findByTestId('inline-pdf-viewer')).toHaveAttribute('data-pdf-url', 'blob:nest-4102');

    fireEvent.click(within(dialog).getByRole('button', { name: 'Close preview' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Open nest PDF for CNC# 4102' })).toBeInTheDocument();
  });

  it('opens the nest PDF from the keyboard and reports a missing PDF instead of an empty viewer', async () => {
    const user = userEvent.setup();
    mockApi.fetchLaserNestDocument.mockRejectedValue({ response: { status: 404 } });
    const base = heartbeat().active_assignments[0];
    renderWithDashboardContext(
      <MachineStatusPanel
        data={heartbeat({
          work_centers: [center(1, 'Laser 1', { type: 'laser', active_operations: 1, active_people_count: 1 })],
          active_assignments: [
            {
              ...base,
              work_center: { id: 1, code: 'LSR-1', name: 'Laser 1', status: 'in_use', type: 'laser' },
              operation: {
                id: 901,
                name: 'Laser Cut - 08001',
                status: 'in_progress',
                quantity_ordered: 2,
                quantity_complete: 0,
                laser_nest: {
                  id: 80,
                  nest_name: '08001',
                  cnc_number: '08001',
                  cnc_file_name: null,
                  revision: 'A',
                },
              },
            },
          ],
        })}
      />
    );

    const cnc = screen.getByRole('button', { name: 'Open nest PDF for CNC# 08001' });
    cnc.focus();
    await user.keyboard('{Enter}');
    expect(await screen.findByText('Nest PDF not available.')).toBeInTheDocument();
    expect(screen.queryByTestId('inline-pdf-viewer')).not.toBeInTheDocument();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(cnc).toHaveFocus();
  });

  it('keeps a long nest file name fully readable on the CNC button', () => {
    const longFile = 'LASER-NEST-PROGRAM-06779-REV-B-FULL-SHEET.nc';
    const base = heartbeat().active_assignments[0];
    renderWithDashboardContext(
      <MachineStatusPanel
        data={heartbeat({
          work_centers: [center(1, 'Laser 1', { type: 'laser', active_operations: 1, active_people_count: 1 })],
          active_assignments: [
            {
              ...base,
              work_center: { id: 1, code: 'LSR-1', name: 'Laser 1', status: 'in_use', type: 'laser' },
              operation: {
                id: 901,
                name: 'Laser Cut',
                status: 'in_progress',
                quantity_ordered: 2,
                quantity_complete: 0,
                laser_nest: {
                  id: 77,
                  nest_name: 'Sheet A',
                  cnc_number: null,
                  cnc_file_name: longFile,
                  revision: 'A',
                },
              },
            },
          ],
        })}
      />
    );

    const button = screen.getByRole('button', { name: `Open nest PDF for ${longFile}` });
    expect(button).toHaveTextContent(longFile);
    expect(button).toHaveClass('max-w-full', 'break-words', 'whitespace-normal');
    expect(button).not.toHaveClass('truncate');
  });

  it('renders machine names as plain text when neither Dispatch nor Scheduling can be opened', () => {
    renderWithDashboardContext(<MachineStatusPanel data={heartbeat()} />, {
      env: { canOpen: href => href.startsWith('/work-orders') },
    });
    expect(screen.queryByRole('link', { name: 'Mill 1' })).not.toBeInTheDocument();
    expect(screen.getByText('Mill 1')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'WO-77' })).toHaveAttribute('href', '/work-orders/77');
  });

  it('shows the empty state when no machines are set up', () => {
    renderWithDashboardContext(<MachineStatusPanel data={heartbeat({ work_centers: [], active_assignments: [] })} />);
    expect(screen.getByText('No machines set up')).toBeInTheDocument();
  });

  it('lists running work, then queued or other non-idle machines, then idle machines with nothing queued', () => {
    const running = heartbeat().active_assignments[0];
    renderWithDashboardContext(
      <MachineStatusPanel
        data={heartbeat({
          work_centers: [
            center(1, 'Idle Alpha', { queued_operations: 0, active_operations: 0 }),
            center(2, 'Queued Zebra', { queued_operations: 4, active_operations: 0 }),
            center(3, 'Running Zebra', { queued_operations: 0, active_operations: 0, active_people_count: 1 }),
            center(4, 'Running Alpha', { queued_operations: 9, active_operations: 1, active_people_count: 1 }),
            center(5, 'Idle Zebra', { queued_operations: 0, active_operations: 0 }),
            center(6, 'Queued Alpha', { queued_operations: 1, active_operations: 0 }),
            center(7, 'Down Press', { queued_operations: 0, active_operations: 1, active_people_count: 1 }),
            center(8, 'Setup Bay', { queued_operations: 0, active_operations: 0, status: 'setup' }),
            center(9, 'Hold Bay', { queued_operations: 0, active_operations: 0, status: 'on hold' }),
            center(10, 'Active Job', { queued_operations: 0, active_operations: 2 }),
            center(11, 'Blocked Mill', { queued_operations: 0, active_operations: 0 }),
            center(12, 'Maint Job', { queued_operations: 0, active_operations: 1, status: 'maintenance' }),
            center(13, 'Maint Idle', { queued_operations: 0, active_operations: 0, status: 'offline' }),
          ],
          active_assignments: [
            {
              ...running,
              work_center: { id: 4, code: 'WC-4', name: 'Running Alpha', status: 'in_use', type: 'lathe' },
            },
          ],
        })}
      />,
      {
        sources: {
          downtime: readySource([downtimeEvent(7)]),
          wallboard: readySource(
            wallboard({
              work_centers: [
                {
                  id: 11,
                  code: 'WC-11',
                  name: 'Blocked Mill',
                  status: null,
                  active_jobs: [],
                  queued_count: 0,
                  blocked_count: 2,
                  down: null,
                },
              ],
            })
          ),
        },
      }
    );

    const machines = screen.getByRole('list', { name: 'Machines' });
    const names = within(machines)
      .getAllByRole('listitem')
      .map(item => within(item).getAllByRole('link')[0].textContent);
    // Alphabetical would lead with Active Job, Blocked Mill, Down Press, Hold Bay, Idle Alpha.
    // Running stays above every queued tile, and every queued tile stays above idle-with-zero.
    // Setup and hold are not work-center statuses, so those names sort with the idle machines.
    expect(names).toEqual([
      'Active Job',
      'Maint Job',
      'Running Alpha',
      'Running Zebra',
      'Blocked Mill',
      'Down Press',
      'Queued Alpha',
      'Queued Zebra',
      'Hold Bay',
      'Idle Alpha',
      'Idle Zebra',
      'Maint Idle',
      'Setup Bay',
    ]);
  });

  it('does not sort a stale wallboard job as running when the heartbeat shows an idle machine', () => {
    const staleJob = {
      wo_number: 'WO-STALE',
      part_number: 'P-1',
      op_name: 'Turn',
      operator_name: 'Sam O.',
      elapsed_minutes: 12,
      qty_done: 1,
      qty_target: 4,
    };
    renderWithDashboardContext(
      <MachineStatusPanel
        data={heartbeat({
          work_centers: [
            center(1, 'Aaa Stale', { queued_operations: 0, active_operations: 0, active_people_count: 0 }),
            center(2, 'Queued Stale', { queued_operations: 3, active_operations: 0, active_people_count: 0 }),
            center(3, 'Heartbeat Job', { queued_operations: 0, active_operations: 1, active_people_count: 0 }),
            center(4, 'Idle Beta', { queued_operations: 0, active_operations: 0 }),
          ],
          active_assignments: [],
        })}
      />,
      {
        sources: {
          wallboard: readySource(
            wallboard({
              work_centers: [
                {
                  id: 1,
                  code: 'WC-1',
                  name: 'Aaa Stale',
                  status: 'available',
                  active_jobs: [staleJob],
                  queued_count: 0,
                  blocked_count: 0,
                  down: null,
                },
                {
                  id: 2,
                  code: 'WC-2',
                  name: 'Queued Stale',
                  status: 'available',
                  active_jobs: [staleJob],
                  queued_count: 3,
                  blocked_count: 0,
                  down: null,
                },
              ],
            })
          ),
        },
      }
    );

    const machines = screen.getByRole('list', { name: 'Machines' });
    const tileFor = (name: string) => within(machines).getByRole('link', { name }).closest('li') as HTMLElement;
    expect(tileFor('Aaa Stale')).toHaveTextContent('Idle');
    expect(tileFor('Queued Stale')).toHaveTextContent('Idle');
    expect(tileFor('Heartbeat Job')).toHaveTextContent('Idle');
    const names = within(machines)
      .getAllByRole('listitem')
      .map(item => within(item).getAllByRole('link')[0].textContent);
    expect(names).toEqual(['Heartbeat Job', 'Queued Stale', 'Aaa Stale', 'Idle Beta']);
  });
});

const row = (overrides: Partial<WorkOrderDueDateRow>): WorkOrderDueDateRow => ({
  id: 1,
  work_order_number: 'WO-1',
  unit_number: null,
  customer_name: 'Acme',
  customer_po: null,
  part_number: 'P-1',
  part_name: null,
  status: 'in_progress',
  priority: 3,
  quantity_ordered: 1,
  quantity_complete: 0,
  due_date: '2026-11-11',
  must_ship_by: null,
  promise_date: '2026-11-11',
  basis_date: '2026-11-11',
  planned_start: null,
  planned_end: null,
  actual_start: null,
  actual_end: null,
  planned_start_date: null,
  planned_end_date: null,
  actual_start_date: null,
  actual_end_date: null,
  progress_percent: 10,
  current_operation: { operation_number: '30', name: 'Weld', work_center_name: 'Weld 1' },
  risk: 'at_risk',
  days_late: 0,
  is_overdue_carryover: false,
  ...overrides,
});

const dueDates = (rows: WorkOrderDueDateRow[]): WorkOrderDueDatesResponse => ({
  today: '2026-11-11',
  start: '2026-11-11',
  end: '2026-11-17',
  basis: 'promise',
  truncated: false,
  counts: { late: 0, at_risk: 0, on_track: 0, not_released: 0, complete: 0 },
  rows,
});

describe('LateJobsPanel', () => {
  it('lists late and at-risk jobs by promise date with what each one is waiting on', () => {
    renderWithDashboardContext(<LateJobsPanel />, {
      sources: {
        dueDates: readySource(
          dueDates([
            row({ id: 3, work_order_number: 'WO-3', promise_date: '2026-11-12', basis_date: '2026-11-12' }),
            row({
              id: 1,
              work_order_number: 'WO-1',
              status: 'on_hold',
              risk: 'late',
              days_late: 4,
              promise_date: '2026-11-07',
              basis_date: '2026-11-07',
            }),
            row({ id: 2, work_order_number: 'WO-2', risk: 'on_track' }),
            row({
              id: 4,
              work_order_number: 'WO-4',
              risk: 'late',
              days_late: 1,
              promise_date: '2026-11-10',
              basis_date: '2026-11-10',
            }),
          ])
        ),
        wallboard: readySource(wallboard({ jobs: [{ wo_number: 'WO-4', down: true }] })),
      },
    });
    const links = screen.getAllByRole('link', { name: /^WO-\d$/ }).map(link => link.textContent);
    expect(links).toEqual(['WO-1', 'WO-4', 'WO-3']);
    expect(screen.getByText('On hold', { selector: 'span[title]' })).toBeInTheDocument();
    expect(screen.getByText('Machine down')).toBeInTheDocument();
    expect(screen.getByText('Queued: Op 30 Weld')).toBeInTheDocument();
    expect(screen.getByText(/4d late/)).toBeInTheDocument();
    expect(screen.getByText('Tomorrow')).toBeInTheDocument();
    expect(screen.getByText('2 late · 1 at risk · by promise date')).toBeInTheDocument();
  });

  it(`caps the table at ${LATE_JOBS_ROW_LIMIT} rows and says how many there are`, () => {
    const rows = Array.from({ length: LATE_JOBS_ROW_LIMIT + 3 }, (_, index) =>
      row({ id: index + 1, work_order_number: `WO-${100 + index}` })
    );
    renderWithDashboardContext(<LateJobsPanel />, { sources: { dueDates: readySource(dueDates(rows)) } });
    expect(screen.getAllByRole('link', { name: /^WO-1\d\d$/ })).toHaveLength(LATE_JOBS_ROW_LIMIT);
    expect(screen.getByText(`${LATE_JOBS_ROW_LIMIT} shown of ${LATE_JOBS_ROW_LIMIT + 3} total`)).toBeInTheDocument();
  });

  it('opens the work order from a row click, the same place its number links to', () => {
    renderWithDashboardContext(
      <Routes>
        <Route path="/" element={<LateJobsPanel />} />
        <Route path="/work-orders/:id" element={<p>Work order page</p>} />
      </Routes>,
      { sources: { dueDates: readySource(dueDates([row({ id: 9, work_order_number: 'WO-9' })])) } }
    );
    expect(screen.getByRole('link', { name: 'WO-9' })).toHaveAttribute('href', '/work-orders/9');
    fireEvent.click(screen.getByText('Acme'));
    expect(screen.getByText('Work order page')).toBeInTheDocument();
  });

  it('renders the empty, loading, forbidden and failed states inside the panel', () => {
    const empty = renderWithDashboardContext(<LateJobsPanel />, {
      sources: { dueDates: readySource(dueDates([row({ risk: 'on_track' })])) },
    });
    expect(screen.getByText('Nothing late or at risk')).toBeInTheDocument();
    empty.unmount();

    const loading = renderWithDashboardContext(<LateJobsPanel />, { sources: { dueDates: EMPTY_SOURCE_STATE } });
    expect(within(loading.container).getByRole('status')).toHaveTextContent('Loading late and at-risk jobs');
    loading.unmount();

    const forbidden = renderWithDashboardContext(<LateJobsPanel />, { env: { isEligible: () => false } });
    expect(screen.getByText('Not available for your role')).toBeInTheDocument();
    forbidden.unmount();

    const failed = renderWithDashboardContext(<LateJobsPanel />, {
      sources: { dueDates: { ...EMPTY_SOURCE_STATE, loading: false, error: 'Could not refresh' } },
    });
    fireEvent.click(within(failed.container).getByRole('button', { name: 'Retry' }));
    expect(failed.refresh).toHaveBeenCalledWith(true);
  });
});

describe('TodaysOutputPanel', () => {
  it('lists the latest completions with their machine, linking the work order by number', () => {
    renderWithDashboardContext(
      <TodaysOutputPanel
        data={heartbeat({
          recent_completions: [
            {
              work_order_number: 'WO-55',
              operation_name: 'Deburr',
              work_center_name: 'Mill 1',
              quantity_complete: 12,
              completed_at: '2026-11-11T14:30:00Z',
            },
          ],
        })}
      />,
      { sources: { wallboard: readySource(wallboard({ today: null })) } }
    );
    expect(screen.getByText("Today's totals are unavailable")).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'WO-55' })).toHaveAttribute('href', '/work-orders?search=WO-55&cots=1');
    expect(screen.getByText('Deburr · Mill 1')).toBeInTheDocument();
    expect(screen.getByText('12 pcs')).toBeInTheDocument();
  });
});

describe('MachineLoadPanel', () => {
  const capacity: CapacityHeatmapResponse = {
    start_date: '2026-11-11',
    end_date: '2026-11-17',
    overload_cells: 0,
    overloaded_work_centers: [],
    work_centers: [
      {
        work_center_id: 4,
        work_center_code: 'WC-4',
        work_center_name: 'Weld 1',
        capacity_hours_per_day: 8,
        days: [
          {
            date: '2026-11-11',
            scheduled_hours: 7.4,
            capacity_hours: 8,
            utilization_pct: 92.5,
            job_count: 2,
            overloaded: false,
          },
        ],
      },
    ],
  };

  it('colors 90% and up amber and links each machine to its schedule', () => {
    renderWithDashboardContext(<MachineLoadPanel />, { sources: { capacity: readySource(capacity) } });
    const cell = screen.getByRole('link', { name: /WC-4 .*Near full/ });
    expect(cell).toHaveAttribute('href', '/scheduling?work_center=4');
    expect(cell.className).toMatch(/bg-amber-500/);
  });

  it('renders plain cells when Scheduling cannot be opened', () => {
    renderWithDashboardContext(<MachineLoadPanel />, {
      sources: { capacity: readySource(capacity) },
      env: { canOpen: () => false },
    });
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText(/WC-4 .*Near full/)).toBeInTheDocument();
  });
});

describe('LateJobsPanel ordering and links', () => {
  it('sorts by promise date, falling back to the basis date, then by work-order number', () => {
    renderWithDashboardContext(<LateJobsPanel />, {
      sources: {
        dueDates: readySource(
          dueDates([
            // must_ship_by earlier than due_date: the server's promise date is the must-ship-by.
            row({
              id: 5,
              work_order_number: 'WO-5',
              due_date: '2026-11-15',
              must_ship_by: '2026-11-12',
              promise_date: '2026-11-12',
              basis_date: '2026-11-12',
            }),
            row({
              id: 6,
              work_order_number: 'WO-6',
              due_date: '2026-11-13',
              promise_date: '2026-11-13',
              basis_date: '2026-11-13',
            }),
            // No promise date on the row: placed by its basis date.
            row({ id: 7, work_order_number: 'WO-7', promise_date: null, basis_date: '2026-11-11' }),
            row({ id: 8, work_order_number: 'WO-8', promise_date: '2026-11-12', basis_date: '2026-11-12' }),
            row({ id: 9, work_order_number: 'WO-9', risk: 'not_released' }),
            row({ id: 10, work_order_number: 'WO-10', risk: 'complete' }),
          ])
        ),
      },
    });
    const links = screen.getAllByRole('link', { name: /^WO-\d+$/ }).map(link => link.textContent);
    expect(links).toEqual(['WO-7', 'WO-5', 'WO-8', 'WO-6']);
    expect(screen.getByText('Today')).toBeInTheDocument();
  });

  it('keeps the oldest promises when it caps the table', () => {
    const rows = Array.from({ length: LATE_JOBS_ROW_LIMIT + 2 }, (_, index) => {
      // Listed newest first so the cap cannot pass by keeping input order.
      const day = String(28 - index).padStart(2, '0');
      return row({
        id: index + 1,
        work_order_number: `WO-${200 + index}`,
        promise_date: `2026-10-${day}`,
        basis_date: `2026-10-${day}`,
        risk: 'late',
        days_late: index + 1,
      });
    });
    renderWithDashboardContext(<LateJobsPanel />, { sources: { dueDates: readySource(dueDates(rows)) } });
    const shown = screen.getAllByRole('link', { name: /^WO-2\d\d$/ }).map(link => link.textContent);
    expect(shown).toHaveLength(LATE_JOBS_ROW_LIMIT);
    expect(shown[0]).toBe(`WO-${200 + LATE_JOBS_ROW_LIMIT + 1}`);
    // The two newest promises are the ones left off.
    expect(shown).not.toContain('WO-200');
    expect(shown).not.toContain('WO-201');
    expect(screen.getByText(`${LATE_JOBS_ROW_LIMIT + 2} late · 0 at risk · by promise date`)).toBeInTheDocument();
  });

  it('renders numbers as text, omits the header link and ignores row clicks when nothing can be opened', () => {
    renderWithDashboardContext(
      <Routes>
        <Route path="/" element={<LateJobsPanel />} />
        <Route path="/work-orders/:id" element={<p>Work order page</p>} />
      </Routes>,
      {
        sources: { dueDates: readySource(dueDates([row({ id: 9, work_order_number: 'WO-9' })])) },
        env: { canOpen: () => false },
      }
    );
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText('WO-9')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Acme'));
    expect(screen.queryByText('Work order page')).not.toBeInTheDocument();
  });

  it('links the header to the due dates board filtered to at-risk work', () => {
    renderWithDashboardContext(<LateJobsPanel />, { sources: { dueDates: readySource(dueDates([])) } });
    expect(screen.getByRole('link', { name: 'Open the due dates board' })).toHaveAttribute(
      'href',
      '/due-dates?view=board&only=risk'
    );
  });

  it('says "Not available for your role" when the server refuses due dates', () => {
    renderWithDashboardContext(<LateJobsPanel />, {
      sources: { dueDates: { ...EMPTY_SOURCE_STATE, loading: false, forbidden: true } },
    });
    expect(screen.getByText('Not available for your role')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
  });
});

describe('MachineStatusPanel links', () => {
  it('falls back from Dispatch to Scheduling for each machine and the header', () => {
    renderWithDashboardContext(<MachineStatusPanel data={heartbeat()} />, {
      env: { canOpen: href => !href.startsWith('/dispatch') },
    });
    expect(screen.getByRole('link', { name: 'Mill 1' })).toHaveAttribute('href', '/scheduling?work_center=1');
    expect(screen.queryByRole('link', { name: 'Open the dispatch board' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open machine queues in scheduling' })).toHaveAttribute(
      'href',
      '/scheduling'
    );
  });

  it('prefers the Dispatch machine view when the viewer may dispatch', () => {
    renderWithDashboardContext(<MachineStatusPanel data={heartbeat()} />);
    expect(screen.getByRole('link', { name: 'Mill 1' })).toHaveAttribute('href', '/dispatch?view=machines&machine=1');
    expect(screen.getByRole('link', { name: 'Open the dispatch board' })).toHaveAttribute(
      'href',
      '/dispatch?view=machines'
    );
  });

  it('drops the header link when neither Dispatch nor Scheduling can be opened', () => {
    renderWithDashboardContext(<MachineStatusPanel data={heartbeat()} />, { env: { canOpen: () => false } });
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText('WO-77')).toBeInTheDocument();
  });

  it("reads the wallboard's per-machine down flag when the downtime source is not offered", () => {
    renderWithDashboardContext(<MachineStatusPanel data={heartbeat()} />, {
      sources: {
        wallboard: readySource(
          wallboard({
            work_centers: [
              {
                id: 4,
                code: 'WC-4',
                name: 'Weld 1',
                status: null,
                active_jobs: [],
                queued_count: 3,
                blocked_count: 0,
                down: { category: 'no_operator', since: null, minutes: 90 },
              },
            ],
          })
        ),
      },
      env: { isEligible: key => key !== 'downtime' },
    });
    const weld = screen.getByRole('link', { name: 'Weld 1' }).closest('li') as HTMLElement;
    expect(weld).toHaveTextContent('Down');
    expect(weld).toHaveTextContent('No operator · 1h 30m · 2 queued');
  });
});

describe('TodaysOutputPanel states and links', () => {
  const today = {
    ops_completed: 7,
    pieces_completed: 12.5,
    wos_completed: 2,
    operators_on_clock: 3,
    hours_logged: 14.25,
    receipts: 1,
    scrap_events: 2,
  };

  it('links every stat and the header, and renders them as text when refused', () => {
    const allowed = renderWithDashboardContext(<TodaysOutputPanel data={heartbeat()} />, {
      sources: { wallboard: readySource(wallboard({ today })) },
    });
    expect(screen.getByText('Pieces done').closest('a')).toHaveAttribute('href', '/analytics/production');
    expect(screen.getByText('12.5')).toBeInTheDocument();
    expect(screen.getByText('14.3h')).toBeInTheDocument();
    expect(screen.getByText('Scrap events').closest('a')).toHaveAttribute('href', '/analytics/quality');
    expect(screen.getByRole('link', { name: 'Open production analytics' })).toBeInTheDocument();
    allowed.unmount();

    renderWithDashboardContext(<TodaysOutputPanel data={heartbeat()} />, {
      sources: { wallboard: readySource(wallboard({ today })) },
      env: { canOpen: () => false },
    });
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText('Operations done')).toBeInTheDocument();
  });

  it('shows Retry when the wallboard failed and the role notice when it is refused', () => {
    const failed = renderWithDashboardContext(<TodaysOutputPanel data={heartbeat()} />, {
      sources: { wallboard: { ...EMPTY_SOURCE_STATE, loading: false, error: 'Could not refresh' } },
    });
    expect(within(failed.container).getByText("Today's output is unavailable")).toBeInTheDocument();
    fireEvent.click(within(failed.container).getByRole('button', { name: 'Retry' }));
    expect(failed.refresh).toHaveBeenCalledWith(true);
    failed.unmount();

    renderWithDashboardContext(<TodaysOutputPanel data={heartbeat()} />, { env: { isEligible: () => false } });
    expect(screen.getByText('Not available for your role')).toBeInTheDocument();
  });
});

describe('MachineLoadPanel states', () => {
  const overloaded: CapacityHeatmapResponse = {
    start_date: '2026-11-11',
    end_date: '2026-11-17',
    overload_cells: 1,
    overloaded_work_centers: [1],
    work_centers: [
      {
        work_center_id: 1,
        work_center_code: 'WC-1',
        work_center_name: 'Mill 1',
        capacity_hours_per_day: 8,
        days: [
          {
            date: '2026-11-11',
            scheduled_hours: 10,
            capacity_hours: 8,
            utilization_pct: 125,
            job_count: 3,
            overloaded: true,
          },
        ],
      },
    ],
  };

  it('colors over 100% red and links the header to Scheduling', () => {
    renderWithDashboardContext(<MachineLoadPanel />, { sources: { capacity: readySource(overloaded) } });
    expect(screen.getByRole('link', { name: /WC-1 .*Over capacity/ }).className).toMatch(/bg-red-500/);
    expect(screen.getByRole('link', { name: /WC-1 Mill 1: 125% loaded/ })).toHaveAttribute(
      'href',
      '/scheduling?work_center=1'
    );
    expect(screen.getByRole('link', { name: 'Open scheduling' })).toHaveAttribute('href', '/scheduling');
  });

  it('shows Retry when the heatmap failed and the role notice when it is refused', () => {
    const failed = renderWithDashboardContext(<MachineLoadPanel />, {
      sources: { capacity: { ...EMPTY_SOURCE_STATE, loading: false, error: 'Could not refresh' } },
    });
    expect(within(failed.container).getByText('Machine load is unavailable')).toBeInTheDocument();
    fireEvent.click(within(failed.container).getByRole('button', { name: 'Retry' }));
    expect(failed.refresh).toHaveBeenCalledWith(true);
    failed.unmount();

    renderWithDashboardContext(<MachineLoadPanel />, {
      sources: { capacity: { ...EMPTY_SOURCE_STATE, loading: false, forbidden: true } },
    });
    expect(screen.getByText('Not available for your role')).toBeInTheDocument();
  });
});
