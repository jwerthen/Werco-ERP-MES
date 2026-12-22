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
          nest_name: 'Sheet 1',
          cnc_number: '8001',
          work_order_id: 7,
          work_order_number: 'WO-20261222-001',
          parent_work_order_id: null,
          unit_part_id: null,
          planned_runs: 3,
          material: '304 SS',
          thickness: '0.125',
        },
      ],
    });
  });

  it('lists untagged nests and offers Set assembly', async () => {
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
    expect(screen.getByRole('button', { name: 'Set assembly' })).toBeInTheDocument();
  });
});
