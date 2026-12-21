/**
 * A production employee can be added from a name and an employee ID alone.
 *
 * Locks:
 * 1. Employee ID only (kiosk) preset on Add Person sends no email and no password.
 * 2. Invite mode requires an email and does not send a password.
 * 3. A placeholder address is never shown as if it were a real email, and editing that user
 *    does not send it back.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui';
import Users from './Users';
import { displayEmail, isPlaceholderEmail } from '../utils/placeholderEmail';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getUsers: jest.fn(),
    getPendingUserApprovals: jest.fn(),
    getUserDepartments: jest.fn(),
    createUser: jest.fn(),
    updateUser: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 99, role: 'admin', is_superuser: false }, isAuthenticated: true, isLoading: false }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const BADGE_ONLY_USER = {
  id: 7,
  version: 2,
  email: 'emp-4417@users.werco.com',
  employee_id: '4417',
  first_name: 'Floor',
  last_name: 'Worker',
  role: 'operator',
  department: null,
  is_active: true,
  created_at: '2026-01-01T00:00:00Z',
};

function renderUsers() {
  return render(
    <MemoryRouter initialEntries={['/users']}>
      <ToastProvider>
        <Users />
      </ToastProvider>
    </MemoryRouter>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getUsers.mockResolvedValue([BADGE_ONLY_USER]);
  mockedApi.getPendingUserApprovals.mockResolvedValue([]);
  mockedApi.getUserDepartments.mockResolvedValue({ departments: ['Production'], unlisted: [] });
  mockedApi.createUser.mockResolvedValue({});
  mockedApi.updateUser.mockResolvedValue({});
});

async function openAddUser() {
  renderUsers();
  await screen.findAllByText('Floor Worker');
  fireEvent.click(screen.getAllByRole('button', { name: /Add Person/ })[0]);
  return screen.findByRole('dialog', { name: 'Add Person' });
}

it('creates an operator from a name and an employee ID alone', async () => {
  const dialog = await openAddUser();
  fireEvent.click(within(dialog).getByLabelText(/Employee ID only \(kiosk\)/));
  expect(within(dialog).getByText(/Signs in with Employee ID on shop-floor kiosks/)).toBeInTheDocument();
  expect(within(dialog).queryByLabelText(/^Email/)).not.toBeInTheDocument();
  expect(dialog.querySelector('input[type="password"]')).toBeNull();

  fireEvent.change(within(dialog).getByLabelText(/^First Name/), { target: { value: 'Ana' } });
  fireEvent.change(within(dialog).getByLabelText(/^Last Name/), { target: { value: 'Ruiz' } });
  fireEvent.change(within(dialog).getByRole('textbox', { name: /^Employee ID/ }), { target: { value: ' 5521 ' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }));

  await waitFor(() => expect(mockedApi.createUser).toHaveBeenCalledTimes(1));
  const body = mockedApi.createUser.mock.calls[0][0];
  expect(body).toMatchObject({ employee_id: '5521', first_name: 'Ana', last_name: 'Ruiz', role: 'operator' });
  expect(body).not.toHaveProperty('email');
  expect(body).not.toHaveProperty('password');
});

it('pads a short numeric Employee ID to four digits', async () => {
  const dialog = await openAddUser();
  fireEvent.click(within(dialog).getByLabelText(/Employee ID only \(kiosk\)/));
  fireEvent.change(within(dialog).getByLabelText(/^First Name/), { target: { value: 'Ana' } });
  fireEvent.change(within(dialog).getByLabelText(/^Last Name/), { target: { value: 'Ruiz' } });
  fireEvent.change(within(dialog).getByRole('textbox', { name: /^Employee ID/ }), { target: { value: '7' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }));

  await waitFor(() => expect(mockedApi.createUser).toHaveBeenCalledTimes(1));
  expect(mockedApi.createUser.mock.calls[0][0]).toMatchObject({ employee_id: '0007', role: 'operator' });
});

it('opens the Employee ID kiosk preset from the Admin Settings deep link', async () => {
  render(
    <MemoryRouter initialEntries={['/users?add=person&preset=employee-id']}>
      <ToastProvider>
        <Users />
      </ToastProvider>
    </MemoryRouter>
  );
  const dialog = await screen.findByRole('dialog', { name: 'Add Person' });
  expect(within(dialog).getByLabelText(/Employee ID only \(kiosk\)/)).toBeChecked();
  expect(within(dialog).getByText(/Signs in with Employee ID on shop-floor kiosks/)).toBeInTheDocument();
  expect(within(dialog).queryByLabelText(/^Email/)).not.toBeInTheDocument();
});

it('requires an email when inviting a person to set their own password', async () => {
  const dialog = await openAddUser();
  expect(within(dialog).getByLabelText(/^Email/)).toBeRequired();
  expect(dialog.querySelector('input[type="password"]')).toBeNull();
});

it('never shows a placeholder address as an email, and does not send it back on edit', async () => {
  renderUsers();
  await screen.findAllByText('Floor Worker');
  expect(screen.queryByText('emp-4417@users.werco.com')).not.toBeInTheDocument();
  expect(screen.getAllByText('No email').length).toBeGreaterThan(0);

  fireEvent.click(screen.getAllByRole('button', { name: 'Edit user' })[0]);
  const dialog = await screen.findByRole('dialog', { name: 'Edit User' });
  expect(within(dialog).getByLabelText(/^Email/)).toHaveValue('');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Update' }));
  await waitFor(() => expect(mockedApi.updateUser).toHaveBeenCalledTimes(1));
  expect(mockedApi.updateUser.mock.calls[0][1]).not.toHaveProperty('email');
});

it('keeps a real email required on edit so it cannot be silently blanked', async () => {
  mockedApi.getUsers.mockResolvedValue([{ ...BADGE_ONLY_USER, id: 8, email: 'ana@example.test' }]);
  renderUsers();
  await screen.findAllByText('Floor Worker');
  fireEvent.click(screen.getAllByRole('button', { name: 'Edit user' })[0]);
  const dialog = await screen.findByRole('dialog', { name: 'Edit User' });
  expect(within(dialog).getByLabelText(/^Email/)).toBeRequired();
});

describe('placeholderEmail', () => {
  it('recognises only the minted domains, by exact domain', () => {
    expect(isPlaceholderEmail('emp-1@users.werco.com')).toBe(true);
    expect(isPlaceholderEmail('old@WERCO.LOCAL')).toBe(true);
    expect(isPlaceholderEmail('bob@users.werco.com.example.org')).toBe(false);
    expect(isPlaceholderEmail('bob@werco.com')).toBe(false);
    expect(isPlaceholderEmail('employee-0042@werco.com')).toBe(true);
    expect(isPlaceholderEmail('employee-12345@werco.com')).toBe(false);
    expect(isPlaceholderEmail('employee-0042@werco.com.example.org')).toBe(false);
    expect(isPlaceholderEmail('')).toBe(false);
    expect(isPlaceholderEmail(undefined)).toBe(false);
    expect(displayEmail('emp-1@users.werco.com')).toBe('No email');
    expect(displayEmail('bob@werco.com')).toBe('bob@werco.com');
  });
});
