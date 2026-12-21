import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { TourProvider, useTour } from './TourContext';
import api from '../services/api';

jest.mock('./AuthContext', () => ({
  useAuth: () => ({ user: { id: 7, company_id: 1, role: 'operator' } }),
}));

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getTourCompletions: jest.fn(),
    completeTour: jest.fn(),
    resetTourCompletions: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;
const storageKey = 'werco-completed-tours:1:7';

function Probe() {
  const { completionsReady, isTourComplete, completedTours } = useTour();
  return (
    <div>
      <span>{completionsReady ? 'ready' : 'loading'}</span>
      <span>{isTourComplete('operator-first-shift') ? 'complete' : 'incomplete'}</span>
      <span>{completedTours.join(',') || 'none'}</span>
    </div>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
});

it('does not treat a stale local cache as newer than the server', async () => {
  localStorage.setItem(storageKey, JSON.stringify(['operator-first-shift']));
  mockedApi.getTourCompletions.mockResolvedValue({ completed: [] });
  mockedApi.completeTour.mockResolvedValue({
    completed: [{ tour_id: 'operator-first-shift', completed_at: '2026-12-21T00:00:00Z' }],
  });

  render(
    <TourProvider>
      <Probe />
    </TourProvider>
  );

  expect(screen.getByText('loading')).toBeInTheDocument();
  await waitFor(() => expect(screen.getByText('ready')).toBeInTheDocument());
  expect(screen.getByText('incomplete')).toBeInTheDocument();
  expect(screen.getByText('none')).toBeInTheDocument();
  expect(mockedApi.completeTour).not.toHaveBeenCalled();
  expect(JSON.parse(localStorage.getItem(storageKey) || '[]')).toEqual([]);
});

it('keeps the local cache when the server read fails', async () => {
  localStorage.setItem(storageKey, JSON.stringify(['operator-first-shift']));
  mockedApi.getTourCompletions.mockRejectedValue(new Error('offline'));

  render(
    <TourProvider>
      <Probe />
    </TourProvider>
  );

  await waitFor(() => expect(screen.getByText('ready')).toBeInTheDocument());
  expect(screen.getByText('complete')).toBeInTheDocument();
});

it('marks completions ready only after the server list arrives', async () => {
  let finish!: (value: { completed: Array<{ tour_id: string; completed_at: string }> }) => void;
  mockedApi.getTourCompletions.mockReturnValue(
    new Promise(resolve => {
      finish = resolve;
    })
  );

  render(
    <TourProvider>
      <Probe />
    </TourProvider>
  );

  expect(screen.getByText('loading')).toBeInTheDocument();
  await act(async () => {
    finish({ completed: [{ tour_id: 'operator-first-shift', completed_at: '2026-12-21T00:00:00Z' }] });
  });
  await waitFor(() => expect(screen.getByText('ready')).toBeInTheDocument());
  expect(screen.getByText('complete')).toBeInTheDocument();
});
