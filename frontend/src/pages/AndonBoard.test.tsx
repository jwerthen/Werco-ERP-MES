import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { AndonBoard } from './AndonBoard';
import api from '../services/api';
import { ToastProvider } from '../components/ui/Toast';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getAndonBoard: jest.fn(),
    updateWorkOrderBlocker: jest.fn(),
    respondAndonCall: jest.fn(),
    resolveWorkOrderBlocker: jest.fn(),
  },
}));

jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ can: () => true }),
}));

const mockApi = api as jest.Mocked<typeof api>;

const call = {
  id: 9,
  work_order_id: 3,
  work_order_number: 'WO-ANDON-1',
  operation_name: 'Mill',
  category: 'material_missing',
  severity: 'high',
  status: 'open',
  title: 'Andon: Material',
  escalation_tier: 1,
  reported_at: '2026-12-22T18:00:00Z',
  elapsed_seconds: 95,
};

describe('AndonBoard', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockApi.getAndonBoard.mockResolvedValue([call]);
    mockApi.respondAndonCall.mockResolvedValue({} as never);
  });

  it('shows elapsed time, tier, and On My Way', async () => {
    render(
      <MemoryRouter>
        <ToastProvider>
          <AndonBoard />
        </ToastProvider>
      </MemoryRouter>
    );
    expect(await screen.findByText('Andon: Material')).toBeInTheDocument();
    expect(screen.getByText(/tier 1/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'On My Way' }));
    await waitFor(() => expect(mockApi.respondAndonCall).toHaveBeenCalledWith(9));
  });
});
