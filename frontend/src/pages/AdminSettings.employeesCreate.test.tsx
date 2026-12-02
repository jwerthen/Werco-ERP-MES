/**
 * Admin Settings → Employees → Add Employee creates a badge-only operator.
 *
 * It sends no email and no password: the server stores its undeliverable placeholder
 * address and a random password nobody is told. It used to invent
 * employee-<id>@werco.com, a real-domain address notifications would be mailed to.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import AdminSettings from './AdminSettings';
import { ToastProvider } from '../components/ui/Toast';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: { getUsers: jest.fn(), createUser: jest.fn(), getUserDepartments: jest.fn() },
}));
const mockedApi = api as jest.Mocked<typeof api>;

beforeEach(() => {
  jest.clearAllMocks();
  mockedApi.getUsers.mockResolvedValue([]);
  mockedApi.createUser.mockResolvedValue({});
  mockedApi.getUserDepartments.mockResolvedValue({ departments: ['Production'], unlisted: [] });
});

it('creates the employee with no email and no password', async () => {
  render(
    <MemoryRouter initialEntries={['/admin/settings?tab=employees']}>
      <ToastProvider>
        <AdminSettings />
      </ToastProvider>
    </MemoryRouter>
  );
  await waitFor(() => expect(mockedApi.getUsers).toHaveBeenCalled());
  fireEvent.click(screen.getAllByRole('button', { name: /Add Employee/ })[0]);

  fireEvent.change(await screen.findByLabelText('First Name'), { target: { value: 'Ana' } });
  fireEvent.change(screen.getByLabelText('Last Name'), { target: { value: 'Ruiz' } });
  fireEvent.change(screen.getByLabelText('Employee ID (4 digits)'), { target: { value: '5521' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => expect(mockedApi.createUser).toHaveBeenCalledTimes(1));
  const body = mockedApi.createUser.mock.calls[0][0];
  expect(body).toMatchObject({ employee_id: '5521', first_name: 'Ana', last_name: 'Ruiz', role: 'operator' });
  expect(body).not.toHaveProperty('email');
  expect(body).not.toHaveProperty('password');
});
