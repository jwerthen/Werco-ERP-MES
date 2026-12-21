/**
 * Public hire-invite page: preview the invite, set a password, refuse a bad token.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import api from '../services/api';
import AcceptInvite from './AcceptInvite';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    previewUserInvite: jest.fn(),
    acceptUserInvite: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

function renderInvite(token = 'invite-token') {
  return render(
    <MemoryRouter initialEntries={[`/invite/${token}`]}>
      <Routes>
        <Route path="/invite/:token" element={<AcceptInvite />} />
        <Route path="/login" element={<div>LOGIN_PAGE</div>} />
      </Routes>
    </MemoryRouter>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
});

it('lets the hire set a password from a valid invite', async () => {
  mockedApi.previewUserInvite.mockResolvedValue({
    first_name: 'Invited',
    last_name: 'Hire',
    email: 'invited.hire@werco.com',
    expires_at: '2026-12-28T00:00:00Z',
  });
  mockedApi.acceptUserInvite.mockResolvedValue({ message: 'Password set successfully' });

  renderInvite();
  expect(await screen.findByText(/Welcome, Invited Hire/)).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText(/^Password/), { target: { value: 'HarborDock-2026' } });
  fireEvent.change(screen.getByLabelText(/^Confirm password/), { target: { value: 'HarborDock-2026' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save password' }));

  await waitFor(() => expect(mockedApi.acceptUserInvite).toHaveBeenCalledWith('invite-token', 'HarborDock-2026'));
  expect(await screen.findByText(/Your password is set/)).toBeInTheDocument();
});

it('shows the same refusal for an invalid invite', async () => {
  mockedApi.previewUserInvite.mockRejectedValue(new Error('not found'));
  renderInvite('bad-token');
  expect(await screen.findByRole('alert')).toHaveTextContent('This invite link is invalid or has expired');
  expect(screen.queryByLabelText(/^Password/)).not.toBeInTheDocument();
});
