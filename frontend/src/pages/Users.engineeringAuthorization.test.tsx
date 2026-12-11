/**
 * Users → Engineering (per-user Engineering authorization, Admin only).
 *
 *   1. the column (state, who granted it and when, Central time) is Admin-only;
 *      a Manager's read-only list never shows it;
 *   2. Admin / Manager rows read "Via role" with no Grant (the role already carries it);
 *   3. grant / revoke needs a reason and sends PUT /users/{id}/engineering-authorization
 *      with the flipped flag;
 *   4. non-optimistic: the list reloads on success; a refusal is shown verbatim in the
 *      dialog and as a toast, and nothing reloads.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui';
import Users from './Users';
import { formatCentralDateTime } from '../utils/centralTime';
import type { User } from '../types';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getUsers: jest.fn(),
    getPendingUserApprovals: jest.fn(),
    setUserExportAuthorization: jest.fn(),
    updateEngineeringAuthorization: jest.fn(),
  },
}));

let mockAuthUser: { id: number; role: string; is_superuser: boolean } = { id: 99, role: 'admin', is_superuser: false };
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: mockAuthUser, isAuthenticated: true, isLoading: false }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const GRANTED_AT = '2026-12-02T15:30:00Z';
const base = {
  version: 1,
  is_superuser: false,
  is_active: true,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};
const ADMIN: User = {
  ...base,
  id: 99,
  email: 'ana@werco.test',
  employee_id: '1001',
  first_name: 'Ana',
  last_name: 'Ruiz',
  role: 'admin',
  engineering_authorized: false,
};
const GRANTED: User = {
  ...base,
  id: 1,
  email: 'rosa@werco.test',
  employee_id: '40231',
  first_name: 'Rosa',
  last_name: 'Vega',
  role: 'supervisor',
  engineering_authorized: true,
  engineering_authorized_at: GRANTED_AT,
  engineering_authorized_by: 99,
};
const NOT_GRANTED: User = {
  ...base,
  id: 2,
  email: 'sam@werco.test',
  employee_id: '40232',
  first_name: 'Sam',
  last_name: 'Lee',
  role: 'operator',
  engineering_authorized: false,
};

/** The table once the user list has landed (it renders a loading state first). */
async function findLoadedTable(): Promise<HTMLElement> {
  const table = await screen.findByRole('table');
  await within(table).findByText('Rosa Vega');
  return table;
}

function renderUsers() {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/users']}>
        <Users />
      </MemoryRouter>
    </ToastProvider>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockAuthUser = { id: 99, role: 'admin', is_superuser: false };
  mockedApi.getUsers.mockResolvedValue([ADMIN, GRANTED, NOT_GRANTED]);
  mockedApi.getPendingUserApprovals.mockResolvedValue([]);
});

it('an Admin sees who granted Engineering and when, in Central time', async () => {
  renderUsers();
  const table = await findLoadedTable();
  expect(within(table).getByRole('columnheader', { name: /^Engineering/ })).toBeInTheDocument();
  expect(within(table).getByText(`by Ana Ruiz · ${formatCentralDateTime(GRANTED_AT)}`)).toBeInTheDocument();
  expect(
    within(table).getByRole('button', { name: 'Revoke engineering authorization for Rosa Vega' })
  ).toBeInTheDocument();
  expect(
    within(table).getByRole('button', { name: 'Grant engineering authorization for Sam Lee' })
  ).toBeInTheDocument();
});

it('an Admin row reads "Via role" and offers no Grant', async () => {
  renderUsers();
  const table = await findLoadedTable();
  expect(within(table).getByText('Via role')).toBeInTheDocument();
  expect(
    within(table).queryByRole('button', { name: /engineering authorization for Ana Ruiz/ })
  ).not.toBeInTheDocument();
});

it('a Manager never sees the Engineering column', async () => {
  mockAuthUser = { id: 50, role: 'manager', is_superuser: false };
  renderUsers();
  await waitFor(() => expect(screen.getAllByText('Rosa Vega').length).toBeGreaterThan(0));
  expect(screen.queryByRole('columnheader', { name: /^Engineering/ })).not.toBeInTheDocument();
  expect(screen.queryAllByRole('button', { name: /engineering authorization for/ })).toHaveLength(0);
});

it('granting requires a reason, sends the flipped flag and reloads the list', async () => {
  mockedApi.updateEngineeringAuthorization.mockResolvedValue({ ...NOT_GRANTED, engineering_authorized: true });
  renderUsers();
  const table = await findLoadedTable();
  fireEvent.click(within(table).getByRole('button', { name: 'Grant engineering authorization for Sam Lee' }));
  const dialog = await screen.findByRole('dialog', { name: /Engineering authorization — Sam Lee/ });

  fireEvent.click(within(dialog).getByRole('button', { name: 'Grant engineering' }));
  expect(await within(dialog).findByText(/Give a reason/)).toBeInTheDocument();
  expect(mockedApi.updateEngineeringAuthorization).not.toHaveBeenCalled();

  fireEvent.change(within(dialog).getByLabelText(/Reason for granting/), {
    target: { value: ' Owns the fixture drawings ' },
  });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Grant engineering' }));
  await waitFor(() =>
    expect(mockedApi.updateEngineeringAuthorization).toHaveBeenCalledWith(2, {
      engineering_authorized: true,
      reason: 'Owns the fixture drawings',
    })
  );
  await waitFor(() =>
    expect(screen.queryByRole('dialog', { name: /Engineering authorization/ })).not.toBeInTheDocument()
  );
  expect(mockedApi.getUsers).toHaveBeenCalledTimes(2);
  expect(await screen.findByText('Sam Lee can now do engineering work')).toBeInTheDocument();
});

it('a refused revoke is shown verbatim, toasted, and nothing reloads', async () => {
  const detail = 'Engineering authorization is already off for this user.';
  mockedApi.updateEngineeringAuthorization.mockRejectedValue({ response: { status: 409, data: { detail } } });
  renderUsers();
  const table = await findLoadedTable();
  fireEvent.click(within(table).getByRole('button', { name: 'Revoke engineering authorization for Rosa Vega' }));
  const dialog = await screen.findByRole('dialog', { name: /Engineering authorization — Rosa Vega/ });
  expect(within(dialog).getByText('Ana Ruiz')).toBeInTheDocument();

  fireEvent.change(within(dialog).getByLabelText(/Reason for revoking/), { target: { value: 'Moved to shipping' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Revoke engineering' }));
  expect(await within(dialog).findByRole('alert')).toHaveTextContent(detail);
  // The same server detail also reaches the toast stack (outside the dialog).
  await waitFor(() => expect(screen.getAllByText(detail).length).toBeGreaterThanOrEqual(2));
  expect(mockedApi.updateEngineeringAuthorization).toHaveBeenCalledWith(1, {
    engineering_authorized: false,
    reason: 'Moved to shipping',
  });
  expect(mockedApi.getUsers).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('dialog', { name: /Engineering authorization — Rosa Vega/ })).toBeInTheDocument();
});
