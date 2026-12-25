import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui';
import NestsWithNoAssembly from './NestsWithNoAssembly';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getNestsWithNoAssembly: jest.fn(),
    getParts: jest.fn(),
    setLaserNestUnit: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

describe('NestsWithNoAssembly', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedApi.getParts.mockResolvedValue([]);
    mockedApi.getNestsWithNoAssembly.mockResolvedValue({
      total: 1,
      limit: 50,
      offset: 0,
      items: [
        {
          laser_nest_id: 9,
          work_order_id: 7,
          work_order_number: 'WO-20261222-001',
          parent_work_order_id: null,
          nest_count: 2,
          untagged_count: 2,
          total_planned_runs: 5,
          sheet_summary: '304 SS 0.125',
          programs: [
            {
              laser_nest_id: 9,
              nest_name: 'Sheet 1',
              cnc_number: '8001',
              unit_part_id: null,
              planned_runs: 3,
              material: '304 SS',
              thickness: '0.125',
              sheet_size: null,
            },
            {
              laser_nest_id: 10,
              nest_name: 'Sheet 2',
              cnc_number: '8002',
              unit_part_id: null,
              planned_runs: 2,
              material: '304 SS',
              thickness: '0.125',
              sheet_size: null,
            },
          ],
        },
      ],
    });
  });

  it('lists one row per laser work order and offers one Set assembly', async () => {
    render(
      <ToastProvider>
        <MemoryRouter>
          <NestsWithNoAssembly />
        </MemoryRouter>
      </ToastProvider>
    );
    expect(await screen.findByRole('heading', { name: 'Nests with no assembly' })).toBeInTheDocument();
    await waitFor(() => expect(mockedApi.getNestsWithNoAssembly).toHaveBeenCalled());
    expect(screen.getByText('WO-20261222-001')).toBeInTheDocument();
    expect(screen.getByText('2 programs')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Set assembly' })).toHaveLength(1);
    await waitFor(() =>
      expect(mockedApi.getParts).toHaveBeenCalledWith({
        part_type: 'assembly',
        active_only: true,
        top_level_only: true,
        limit: 500,
      })
    );
  });
});
