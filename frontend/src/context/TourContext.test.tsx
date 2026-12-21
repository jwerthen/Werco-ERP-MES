import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Tour, TourProvider, useTour } from './TourContext';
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

const SAMPLE_TOUR: Tour = {
  id: 'operator-first-shift',
  name: 'First shift',
  description: 'Walk the floor',
  steps: [
    { target: 'a', title: 'One', description: 'First step' },
    { target: 'b', title: 'Two', description: 'Second step' },
    { target: 'c', title: 'Three', description: 'Third step' },
  ],
};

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

function Player() {
  const { completionsReady, activeTour, currentStepIndex, startTour, nextStep } = useTour();
  return (
    <div>
      <span>{completionsReady ? 'ready' : 'loading'}</span>
      <span data-testid="active">{activeTour?.id ?? 'none'}</span>
      <span data-testid="step">{currentStepIndex}</span>
      <button type="button" onClick={() => startTour(SAMPLE_TOUR)}>
        auto start
      </button>
      <button type="button" onClick={() => startTour(SAMPLE_TOUR, { explicit: true })}>
        replay
      </button>
      <button type="button" onClick={() => nextStep()}>
        next
      </button>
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

it('keeps a step advanced while an empty completion list is still loading', async () => {
  let finish!: (value: { completed: Array<{ tour_id: string; completed_at: string }> }) => void;
  mockedApi.getTourCompletions.mockReturnValue(
    new Promise(resolve => {
      finish = resolve;
    })
  );

  render(
    <TourProvider>
      <Player />
    </TourProvider>
  );

  fireEvent.click(screen.getByRole('button', { name: 'auto start' }));
  fireEvent.click(screen.getByRole('button', { name: 'next' }));
  expect(screen.getByTestId('step')).toHaveTextContent('1');

  await act(async () => {
    finish({ completed: [] });
  });
  await waitFor(() => expect(screen.getByText('ready')).toBeInTheDocument());
  expect(screen.getByTestId('active')).toHaveTextContent('operator-first-shift');
  expect(screen.getByTestId('step')).toHaveTextContent('1');
});

it('keeps a Help replay open when the server already lists that tour', async () => {
  let finish!: (value: { completed: Array<{ tour_id: string; completed_at: string }> }) => void;
  mockedApi.getTourCompletions.mockReturnValue(
    new Promise(resolve => {
      finish = resolve;
    })
  );

  render(
    <TourProvider>
      <Player />
    </TourProvider>
  );

  fireEvent.click(screen.getByRole('button', { name: 'replay' }));
  expect(screen.getByTestId('active')).toHaveTextContent('operator-first-shift');

  await act(async () => {
    finish({ completed: [{ tour_id: 'operator-first-shift', completed_at: '2026-12-21T00:00:00Z' }] });
  });
  await waitFor(() => expect(screen.getByText('ready')).toBeInTheDocument());
  expect(screen.getByTestId('active')).toHaveTextContent('operator-first-shift');
});

it('closes an auto-started tour the server already records as complete', async () => {
  let finish!: (value: { completed: Array<{ tour_id: string; completed_at: string }> }) => void;
  mockedApi.getTourCompletions.mockReturnValue(
    new Promise(resolve => {
      finish = resolve;
    })
  );

  render(
    <TourProvider>
      <Player />
    </TourProvider>
  );

  fireEvent.click(screen.getByRole('button', { name: 'auto start' }));
  expect(screen.getByTestId('active')).toHaveTextContent('operator-first-shift');

  await act(async () => {
    finish({ completed: [{ tour_id: 'operator-first-shift', completed_at: '2026-12-21T00:00:00Z' }] });
  });
  await waitFor(() => expect(screen.getByText('ready')).toBeInTheDocument());
  expect(screen.getByTestId('active')).toHaveTextContent('none');
});
