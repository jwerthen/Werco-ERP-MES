import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import WorkloadDispatchPanel from './WorkloadDispatchPanel';
import api from '../../services/api';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    request: jest.fn(),
  },
}));

const mockedRequest = api.request as jest.Mock;

beforeEach(() => {
  jest.clearAllMocks();
});

it('displays LUMS COR pool, releases recommended WOs, and applies ATC dispatch ranking', async () => {
  const onChanged = jest.fn();
  mockedRequest.mockImplementation(async (cfg: { method: string; url: string }) => {
    if (cfg.url === '/scheduling/workload-control') {
      return {
        as_of: '2026-12-29T12:00:00Z',
        parameters: { norm_days: 3, starvation_days: 0.5 },
        summary: {
          active_work_centers: 1,
          starving_work_centers: 1,
          congested_work_centers: 0,
          draft_pool_count: 1,
          recommended_release_count: 1,
          starvation_trigger_count: 1,
          held_in_pool_count: 0,
        },
        recommended_release_ids: [101],
        work_centers: [
          {
            work_center_id: 1,
            code: 'LASER',
            name: 'Fiber Laser',
            capacity_hours_per_day: 8,
            direct_load_hours: 1,
            corrected_aggregate_load_hours: 1,
            projected_corrected_load_hours: 5,
            workload_norm_hours: 24,
            starvation_threshold_hours: 4,
            norm_utilization_pct: 4.2,
            projected_norm_utilization_pct: 20.8,
            queued_op_count: 1,
            upstream_pending_op_count: 0,
            status: 'starving',
          },
        ],
        pre_shop_pool: [
          {
            work_order_id: 101,
            work_order_number: 'WO-101',
            part_number: 'P-101',
            customer_name: 'Acme',
            priority: 1,
            due_date: '2026-12-31',
            slack_hours: 12,
            quantity_ordered: 10,
            total_routing_hours: 4,
            step_count: 1,
            first_work_center_code: 'LASER',
            action: 'release',
            release_reason: 'starvation_trigger',
            reason_detail: 'Continuous starvation trigger on LASER.',
            blocking_work_center_code: null,
            projected_bottleneck_pct: null,
          },
        ],
      };
    }
    if (cfg.url === '/scheduling/workload-control/release-recommended') {
      return { released_count: 1, failed_count: 0, results: [] };
    }
    if (cfg.url === '/scheduling/dispatch-ranking') {
      return {
        work_centers: [
          {
            work_center_id: 1,
            code: 'LASER',
            name: 'Fiber Laser',
            rule: 'atc',
            lookahead_k: 2,
            recommended_operation_ids: [22, 21],
            items: [
              {
                recommended_rank: 1,
                current_position: 2,
                position_delta: 1,
                operation_id: 22,
                work_order_id: 202,
                work_order_number: 'WO-RUSH',
                operation_name: 'Laser Cut',
                part_number: 'P-RUSH',
                priority: 1,
                due_date: '2026-12-30',
                processing_hours: 2,
                slack_hours: -4,
                is_late_risk: true,
                atc_score: 2.5,
                covert_score: 2.5,
              },
            ],
            kpi_comparison: {
              current: { job_count: 2, late_job_count: 1, total_tardiness_hours: 10, weighted_tardiness_hours: 50, mean_flow_time_hours: 9 },
              edd: { job_count: 2, late_job_count: 0, total_tardiness_hours: 0, weighted_tardiness_hours: 0, mean_flow_time_hours: 6 },
              atc: { job_count: 2, late_job_count: 0, total_tardiness_hours: 0, weighted_tardiness_hours: 0, mean_flow_time_hours: 6 },
              covert: { job_count: 2, late_job_count: 0, total_tardiness_hours: 0, weighted_tardiness_hours: 0, mean_flow_time_hours: 6 },
              selected_rule: { job_count: 2, late_job_count: 0, total_tardiness_hours: 0, weighted_tardiness_hours: 0, mean_flow_time_hours: 6 },
              weighted_tardiness_reduction_pct: 100,
            },
          },
        ],
      };
    }
    if (cfg.url === '/scheduling/dispatch-ranking/apply') {
      return { work_center_code: 'LASER', applied_operation_ids: [22, 21] };
    }
    return {};
  });

  render(<WorkloadDispatchPanel onClose={jest.fn()} onChanged={onChanged} />);

  expect(await screen.findByText('WO-101')).toBeInTheDocument();
  expect(screen.getByText('RELEASE · STARVATION')).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: /Release selected \(1\)/i }));
  await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));

  fireEvent.click(screen.getByRole('button', { name: /ATC \/ COVERT Dispatch/i }));
  expect(await screen.findByText('WO-RUSH')).toBeInTheDocument();
  expect(screen.getByText('100%')).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: /Apply ATC run order/i }));
  await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(2));
});
