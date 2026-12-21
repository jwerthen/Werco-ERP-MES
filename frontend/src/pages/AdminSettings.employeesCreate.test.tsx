/**
 * Admin Settings → Employees → Add Employee opens the Users Add Person flow
 * with the Employee ID only (kiosk) preset, instead of creating the account here.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import AdminSettings from './AdminSettings';
import { ToastProvider } from '../components/ui/Toast';

const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useNavigate: () => mockNavigate,
}));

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

it('sends Add Employee to the Users Add Person Employee ID kiosk preset', async () => {
  render(
    <MemoryRouter initialEntries={['/admin/settings?tab=employees']}>
      <ToastProvider>
        <AdminSettings />
      </ToastProvider>
    </MemoryRouter>
  );
  await waitFor(() => expect(mockedApi.getUsers).toHaveBeenCalled());
  fireEvent.click(screen.getAllByRole('button', { name: /Add Employee/ })[0]);
  expect(mockNavigate).toHaveBeenCalledWith('/users?add=person&preset=employee-id');
  expect(mockedApi.createUser).not.toHaveBeenCalled();
});
