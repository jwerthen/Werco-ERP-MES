/**
 * Forced password change for a temporary password.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
import ForcePasswordChange from './ForcePasswordChange';

const mockLogout = jest.fn();
const mockRefreshUser = jest.fn();

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    changeOwnPassword: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 3, email: 'temp.pass@werco.com', role: 'shipping', must_change_password: true },
    logout: mockLogout,
    refreshUser: mockRefreshUser,
    isAuthenticated: true,
    isLoading: false,
  }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

beforeEach(() => {
  jest.clearAllMocks();
});

it('changes the temporary password and lands on the role default', async () => {
  mockedApi.changeOwnPassword.mockResolvedValue({ message: 'ok' });
  mockRefreshUser.mockResolvedValue({
    id: 3,
    email: 'temp.pass@werco.com',
    role: 'shipping',
    must_change_password: false,
  });

  render(
    <MemoryRouter initialEntries={['/change-password']}>
      <Routes>
        <Route path="/change-password" element={<ForcePasswordChange />} />
        <Route path="/shipping" element={<div>SHIPPING_HOME</div>} />
      </Routes>
    </MemoryRouter>
  );

  fireEvent.change(screen.getByLabelText(/^Current password/), { target: { value: 'HarborDock-2026' } });
  fireEvent.change(screen.getByLabelText(/^New password/), { target: { value: 'CedarRiver-2026' } });
  fireEvent.change(screen.getByLabelText(/^Confirm new password/), { target: { value: 'CedarRiver-2026' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save password' }));

  await waitFor(() =>
    expect(mockedApi.changeOwnPassword).toHaveBeenCalledWith({
      current_password: 'HarborDock-2026',
      new_password: 'CedarRiver-2026',
    })
  );
  expect(await screen.findByText('SHIPPING_HOME')).toBeInTheDocument();
});
