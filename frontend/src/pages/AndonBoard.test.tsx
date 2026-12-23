import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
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
    mockApi.resolveWorkOrderBlocker.mockResolvedValue({} as never);
  });

  afterEach(() => {
    jest.useRealTimers();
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

  it('does not double-count elapsed time after a poll refresh', async () => {
    jest.useFakeTimers();
    mockApi.getAndonBoard.mockResolvedValueOnce([call]).mockResolvedValueOnce([{ ...call, elapsed_seconds: 110 }]);
    render(
      <MemoryRouter>
        <ToastProvider>
          <AndonBoard />
        </ToastProvider>
      </MemoryRouter>
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText(/1:35 elapsed/)).toBeInTheDocument();
    await act(async () => {
      await jest.advanceTimersByTimeAsync(5000);
    });
    expect(screen.getByText(/1:40 elapsed/)).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
      await Promise.resolve();
    });
    expect(screen.getByText(/1:50 elapsed/)).toBeInTheDocument();
    expect(screen.queryByText(/1:55 elapsed/)).not.toBeInTheDocument();
  });

  it('warns when resolve leaves the operation on hold', async () => {
    mockApi.resolveWorkOrderBlocker.mockResolvedValue({
      status: 'resolved',
      operation_outcome: {
        operation_id: 4,
        operation_status: 'on_hold',
        operation_resumed: false,
        resume_withheld_reason: 'other_blockers_open',
        operation_still_held: true,
        open_blockers: [
          { id: 10, title: 'Fixture on order', category: 'tooling_missing', severity: 'high', status: 'open' },
        ],
      },
    } as never);
    render(
      <MemoryRouter>
        <ToastProvider>
          <AndonBoard />
        </ToastProvider>
      </MemoryRouter>
    );
    expect(await screen.findByText('Andon: Material')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Resolve' }));
    expect(await screen.findByText(/STILL on hold/i)).toBeInTheDocument();
  });
});
