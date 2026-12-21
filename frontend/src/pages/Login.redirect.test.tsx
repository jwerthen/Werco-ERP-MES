/**
 * Login — role-based default landing (B0.3 "Action Inbox as the front door").
 *
 * Managerial roles (admin/manager/supervisor) land on /action-inbox after login;
 * other roles keep the classic dashboard at "/". AuthContext is mocked at the module
 * boundary; the mocked login persists the signed-in user the same way the real one
 * does (sessionStorage), which is what Login reads to pick the landing path.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import Login from './Login';

const mockNavigate = jest.fn();
const mockLogin = jest.fn();
const mockLoginWithEmployeeId = jest.fn();

jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useNavigate: () => mockNavigate,
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    login: mockLogin,
    loginWithEmployeeId: mockLoginWithEmployeeId,
  }),
}));

const signInAs = async (role: string) => {
  mockLogin.mockImplementation(async () => {
    sessionStorage.setItem('user', JSON.stringify({ id: 1, role }));
  });

  render(
    <MemoryRouter>
      <Login />
    </MemoryRouter>
  );

  fireEvent.change(screen.getByPlaceholderText(/you@werco\.com/), { target: { value: 'user@werco.com' } });
  fireEvent.change(screen.getByPlaceholderText('Enter your password'), { target: { value: 'Password123!' } });
  fireEvent.click(screen.getByRole('button', { name: /sign in/i }));

  await waitFor(() => expect(mockNavigate).toHaveBeenCalled());
};

describe('Login default landing redirect', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    sessionStorage.clear();
  });

  it.each(['admin', 'manager', 'supervisor'])('sends %s users to the Action Inbox', async role => {
    await signInAs(role);
    expect(mockNavigate).toHaveBeenCalledWith('/action-inbox', { replace: true });
  });

  it.each([
    ['quality', '/quality'],
    ['shipping', '/shipping'],
  ])('sends %s users to their role home', async (role, path) => {
    await signInAs(role);
    expect(mockNavigate).toHaveBeenCalledWith(path, { replace: true });
  });

  it('keeps other roles on the classic dashboard', async () => {
    await signInAs('viewer');
    expect(mockNavigate).toHaveBeenCalledWith('/', { replace: true });
  });

  it('sends a password session with a temporary password to change-password', async () => {
    mockLogin.mockImplementation(async () => {
      sessionStorage.setItem('user', JSON.stringify({ id: 1, role: 'quality', must_change_password: true }));
      sessionStorage.setItem('auth_sign_in_method', 'password');
    });
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>
    );
    fireEvent.change(screen.getByPlaceholderText(/you@werco\.com/), { target: { value: 'user@werco.com' } });
    fireEvent.change(screen.getByPlaceholderText('Enter your password'), { target: { value: 'Password123!' } });
    fireEvent.click(screen.getByRole('button', { name: /sign in/i }));
    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/change-password', { replace: true }));
  });

  it('does not send a badge session to change-password', async () => {
    mockLoginWithEmployeeId.mockImplementation(async () => {
      sessionStorage.setItem('user', JSON.stringify({ id: 1, role: 'operator', must_change_password: true }));
      sessionStorage.setItem('auth_sign_in_method', 'employee');
    });
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>
    );
    fireEvent.click(screen.getByRole('button', { name: 'Badge Only' }));
    fireEvent.change(screen.getByLabelText('Employee / Badge ID'), { target: { value: '7' } });
    fireEvent.click(screen.getByRole('button', { name: /sign in/i }));
    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/shop-floor/operations?kiosk=1', { replace: true }));
  });

  it('falls back to the dashboard when no user is stored', async () => {
    mockLogin.mockResolvedValue(undefined);
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>
    );
    fireEvent.change(screen.getByPlaceholderText(/you@werco\.com/), { target: { value: 'user@werco.com' } });
    fireEvent.change(screen.getByPlaceholderText('Enter your password'), { target: { value: 'Password123!' } });
    fireEvent.click(screen.getByRole('button', { name: /sign in/i }));

    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/', { replace: true }));
  });
});
