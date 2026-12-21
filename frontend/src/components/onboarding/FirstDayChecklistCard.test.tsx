import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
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

let mockCompanyId: number | null = 1;
jest.mock('../../context/CompanyContext', () => ({
  useCompany: () => ({ currentCompany: mockCompanyId == null ? null : { id: mockCompanyId } }),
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

function NavButtons() {
  const navigate = useNavigate();
  return (
    <>
      <button type="button" onClick={() => navigate('/work-orders')}>
        Leave home
      </button>
      <button type="button" onClick={() => navigate('/action-inbox')}>
        Back home
      </button>
    </>
  );
}

function cardTree(path = '/action-inbox', withNav = false, strict = false) {
  const tree = (
    <MemoryRouter initialEntries={[path]}>
      {withNav ? <NavButtons /> : null}
      <Routes>
        <Route path="*" element={<FirstDayChecklistCard />} />
      </Routes>
    </MemoryRouter>
  );
  return strict ? <React.StrictMode>{tree}</React.StrictMode> : tree;
}

function renderCard(path = '/action-inbox', withNav = false) {
  return render(cardTree(path, withNav));
}

describe('FirstDayChecklistCard', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockCompanyId = 1;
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

  it('shows a load failure instead of hiding the card', async () => {
    mockedApi.getFirstDayChecklist.mockRejectedValueOnce(new Error('network'));
    renderCard();
    expect(await screen.findByText('Could not load your checklist.')).toBeInTheDocument();
  });

  it('keeps the save failure message after reloading progress', async () => {
    mockedApi.saveFirstDayChecklist.mockRejectedValueOnce(new Error('conflict'));
    renderCard();
    await userEvent.click(await screen.findByLabelText('Read Getting Started'));
    expect(await screen.findByText('Could not save checklist progress.')).toBeInTheDocument();
    await waitFor(() => expect(mockedApi.getFirstDayChecklist).toHaveBeenCalledTimes(2));
    expect(screen.getByText('Could not save checklist progress.')).toBeInTheDocument();
  });

  it('does not reload when the company id first arrives', async () => {
    mockCompanyId = null;
    const view = renderCard();
    expect(await screen.findByTestId('first-day-checklist')).toBeInTheDocument();
    expect(mockedApi.getFirstDayChecklist).toHaveBeenCalledTimes(1);
    mockCompanyId = 1;
    view.rerender(cardTree());
    await waitFor(() => expect(mockedApi.getFirstDayChecklist).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId('first-day-checklist')).toBeInTheDocument();
  });

  it('retries an in-flight load when the first company id does not match', async () => {
    mockCompanyId = null;
    let resolveFirst: (value: typeof managerState) => void = () => undefined;
    mockedApi.getFirstDayChecklist
      .mockImplementationOnce(
        () =>
          new Promise(resolve => {
            resolveFirst = resolve;
          })
      )
      .mockResolvedValueOnce({
        ...managerState,
        company_id: 2,
        items: managerState.items.map(item =>
          item.id === 'read-getting-started' ? { ...item, completed: true } : item
        ),
      });
    const view = renderCard();
    mockCompanyId = 2;
    view.rerender(cardTree());
    resolveFirst(managerState);
    expect(await screen.findByLabelText('Read Getting Started')).toBeChecked();
    expect(mockedApi.getFirstDayChecklist).toHaveBeenCalledTimes(2);
  });

  it('refetches when the first company id is a different company', async () => {
    mockCompanyId = null;
    mockedApi.getFirstDayChecklist
      .mockResolvedValueOnce(managerState)
      .mockResolvedValueOnce({
        ...managerState,
        company_id: 2,
        items: managerState.items.map(item =>
          item.id === 'read-getting-started' ? { ...item, completed: true } : item
        ),
      });
    const view = renderCard();
    expect(await screen.findByLabelText('Read Getting Started')).not.toBeChecked();
    mockCompanyId = 2;
    view.rerender(cardTree());
    expect(await screen.findByLabelText('Read Getting Started')).toBeChecked();
    expect(mockedApi.getFirstDayChecklist).toHaveBeenCalledTimes(2);
  });

  it('refetches when a save lands before a different company id arrives', async () => {
    mockCompanyId = null;
    let resolveSave: (value: typeof managerState) => void = () => undefined;
    mockedApi.saveFirstDayChecklist.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolveSave = resolve;
        })
    );
    mockedApi.getFirstDayChecklist
      .mockResolvedValueOnce(managerState)
      .mockResolvedValueOnce({
        ...managerState,
        company_id: 2,
        items: managerState.items.map(item =>
          item.id === 'open-work-orders' ? { ...item, completed: true } : item
        ),
      });
    const view = renderCard();
    await userEvent.click(await screen.findByLabelText('Read Getting Started'));
    resolveSave({
      ...managerState,
      version: 1,
      items: managerState.items.map(item =>
        item.id === 'read-getting-started' ? { ...item, completed: true } : item
      ),
    });
    await waitFor(() => expect(screen.getByLabelText('Read Getting Started')).toBeChecked());
    mockCompanyId = 2;
    view.rerender(cardTree());
    expect(await screen.findByLabelText('Open Work Orders')).toBeChecked();
    expect(screen.getByLabelText('Read Getting Started')).not.toBeChecked();
  });

  it('keeps a successful save when a reload read the old row', async () => {
    let resolveSave: (value: typeof managerState) => void = () => undefined;
    let resolveReload: (value: typeof managerState) => void = () => undefined;
    mockedApi.saveFirstDayChecklist.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolveSave = resolve;
        })
    );
    mockedApi.getFirstDayChecklist
      .mockResolvedValueOnce(managerState)
      .mockImplementationOnce(
        () =>
          new Promise(resolve => {
            resolveReload = resolve;
          })
      );
    renderCard('/action-inbox', true);
    await userEvent.click(await screen.findByLabelText('Read Getting Started'));
    await userEvent.click(screen.getByRole('button', { name: 'Leave home' }));
    await userEvent.click(screen.getByRole('button', { name: 'Back home' }));
    resolveReload(managerState);
    await waitFor(() => expect(screen.getByLabelText('Read Getting Started')).not.toBeChecked());
    resolveSave({
      ...managerState,
      version: 1,
      items: managerState.items.map(item =>
        item.id === 'read-getting-started' ? { ...item, completed: true } : item
      ),
    });
    await waitFor(() => expect(screen.getByLabelText('Read Getting Started')).toBeChecked());
  });

  it('keeps a successful save when a stale reload finishes under StrictMode', async () => {
    let resolveSave: (value: typeof managerState) => void = () => undefined;
    let resolveReload: (value: typeof managerState) => void = () => undefined;
    mockedApi.saveFirstDayChecklist.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolveSave = resolve;
        })
    );
    mockedApi.getFirstDayChecklist.mockResolvedValue(managerState);
    render(cardTree('/action-inbox', true, true));
    await userEvent.click(await screen.findByLabelText('Read Getting Started'));
    mockedApi.getFirstDayChecklist.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolveReload = resolve;
        })
    );
    await userEvent.click(screen.getByRole('button', { name: 'Leave home' }));
    await userEvent.click(screen.getByRole('button', { name: 'Back home' }));
    resolveSave({
      ...managerState,
      version: 1,
      items: managerState.items.map(item =>
        item.id === 'read-getting-started' ? { ...item, completed: true } : item
      ),
    });
    await waitFor(() => expect(screen.getByLabelText('Read Getting Started')).toBeChecked());
    resolveReload(managerState);
    await waitFor(() => expect(screen.getByLabelText('Read Getting Started')).toBeChecked());
  });

  it('keeps newer progress when a delayed save returns an older version', async () => {
    let resolveSave: (value: typeof managerState) => void = () => undefined;
    mockedApi.saveFirstDayChecklist.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          resolveSave = resolve;
        })
    );
    mockedApi.getFirstDayChecklist.mockResolvedValueOnce(managerState).mockResolvedValueOnce({
      ...managerState,
      version: 2,
      dismissed: true,
      items: managerState.items.map(item => ({ ...item, completed: true })),
    });
    renderCard('/action-inbox', true);
    await userEvent.click(await screen.findByLabelText('Read Getting Started'));
    await userEvent.click(screen.getByRole('button', { name: 'Leave home' }));
    await userEvent.click(screen.getByRole('button', { name: 'Back home' }));
    await waitFor(() => expect(screen.queryByTestId('first-day-checklist')).not.toBeInTheDocument());
    resolveSave({
      ...managerState,
      version: 1,
      items: managerState.items.map(item =>
        item.id === 'read-getting-started' ? { ...item, completed: true } : item
      ),
    });
    await waitFor(() => expect(mockedApi.saveFirstDayChecklist).toHaveBeenCalled());
    expect(screen.queryByTestId('first-day-checklist')).not.toBeInTheDocument();
  });

  it('refetches when the active company changes', async () => {
    const view = renderCard();
    await screen.findByTestId('first-day-checklist');
    expect(mockedApi.getFirstDayChecklist).toHaveBeenCalledTimes(1);
    mockCompanyId = 2;
    view.rerender(cardTree());
    await waitFor(() => expect(mockedApi.getFirstDayChecklist).toHaveBeenCalledTimes(2));
  });

  it('ignores a stale checklist response', async () => {
    let resolveFirst: (value: typeof managerState) => void = () => undefined;
    mockedApi.getFirstDayChecklist
      .mockImplementationOnce(
        () =>
          new Promise(resolve => {
            resolveFirst = resolve;
          })
      )
      .mockResolvedValueOnce({
        ...managerState,
        company_id: 2,
        items: managerState.items.map(item =>
          item.id === 'read-getting-started' ? { ...item, completed: true } : item
        ),
      });
    const view = renderCard();
    mockCompanyId = 2;
    view.rerender(cardTree());
    expect(await screen.findByLabelText('Read Getting Started')).toBeChecked();
    resolveFirst(managerState);
    await waitFor(() => expect(screen.getByLabelText('Read Getting Started')).toBeChecked());
  });

  it('ignores a checklist response that finishes after leaving the home path', async () => {
    let resolveFirst: (value: typeof managerState) => void = () => undefined;
    mockedApi.getFirstDayChecklist
      .mockImplementationOnce(
        () =>
          new Promise(resolve => {
            resolveFirst = resolve;
          })
      )
      .mockResolvedValueOnce({
        ...managerState,
        items: managerState.items.map(item =>
          item.id === 'read-getting-started' ? { ...item, completed: true } : item
        ),
      });
    renderCard('/action-inbox', true);
    await userEvent.click(screen.getByRole('button', { name: 'Leave home' }));
    await waitFor(() => expect(screen.queryByTestId('first-day-checklist')).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole('button', { name: 'Back home' }));
    expect(await screen.findByLabelText('Read Getting Started')).toBeChecked();
    resolveFirst(managerState);
    await waitFor(() => expect(screen.getByLabelText('Read Getting Started')).toBeChecked());
  });
});
