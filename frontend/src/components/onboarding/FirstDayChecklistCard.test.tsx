import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import FirstDayChecklistCard from './FirstDayChecklistCard';
import api from '../../services/api';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getFirstDayChecklist: jest.fn(),
    saveFirstDayChecklist: jest.fn(),
    getKioskFirstShiftChecklist: jest.fn(),
    saveKioskFirstShiftChecklist: jest.fn(),
  },
}));

jest.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 2, role: 'manager', company_id: 1 } }),
}));

jest.mock('../../hooks/usePermissions', () => ({
  usePermissions: () => ({ can: () => true }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const managerState = {
  available: true,
  company_id: 1,
  version: 0,
  role: 'manager',
  title: 'Your First Day',
  items: [
    { id: 'read-getting-started', label: 'Read Getting Started', href: '/help/getting-started', completed: false },
    { id: 'open-work-orders', label: 'Open Work Orders', href: '/work-orders', completed: false },
  ],
  dismissed: false,
  updated_at: null,
  can_edit: true,
};

function renderCard(path = '/action-inbox') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <FirstDayChecklistCard />
    </MemoryRouter>
  );
}

describe('FirstDayChecklistCard', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedApi.getFirstDayChecklist.mockResolvedValue(managerState);
    mockedApi.saveFirstDayChecklist.mockImplementation(async payload => ({
      ...managerState,
      version: 1,
      dismissed: payload.dismissed,
      items: managerState.items.map(item => ({
        ...item,
        completed: payload.completed_item_ids.includes(item.id),
      })),
    }));
  });

  it('renders the manager checklist with deep links on the action inbox', async () => {
    renderCard();
    expect(await screen.findByTestId('first-day-checklist')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Your First Day' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Read Getting Started' })).toHaveAttribute(
      'href',
      '/help/getting-started'
    );
  });

  it('saves a completed item', async () => {
    renderCard();
    const box = await screen.findByLabelText('Read Getting Started');
    await userEvent.click(box);
    await waitFor(() =>
      expect(mockedApi.saveFirstDayChecklist).toHaveBeenCalledWith(
        expect.objectContaining({ completed_item_ids: ['read-getting-started'], dismissed: false })
      )
    );
  });

  it('hides after dismiss', async () => {
    renderCard();
    await screen.findByTestId('first-day-checklist');
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    await waitFor(() => expect(screen.queryByTestId('first-day-checklist')).not.toBeInTheDocument());
  });

  it('does not render off the role home path', async () => {
    renderCard('/work-orders');
    await waitFor(() => expect(mockedApi.getFirstDayChecklist).not.toHaveBeenCalled());
    expect(screen.queryByTestId('first-day-checklist')).not.toBeInTheDocument();
  });
});
