/**
 * Visitor tablet primary actions — Foundry fill, glove-sized targets.
 *
 * Unlock (PIN) and Done (confirmation) stay min-h-20 and uppercase. Their fill
 * is the foundry blue and the label is the primary-content ink. Type size stays
 * text-2xl.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import VisitorSignIn from './VisitorSignIn';
import { postSignIn, stationLogin } from '../services/signinClient';

jest.mock('../services/signinClient', () => ({
  SigninApiError: class SigninApiError extends Error {
    status: number;
    detail: unknown;
    constructor(status: number, detail: unknown, message: string) {
      super(message);
      this.status = status;
      this.detail = detail;
    }
  },
  clearStationToken: jest.fn(),
  getStationToken: jest.fn(() => null),
  postSignIn: jest.fn(),
  postSignOut: jest.fn(),
  stationLogin: jest.fn(),
}));

const mockedStationLogin = stationLogin as jest.Mock;
const mockedPostSignIn = postSignIn as jest.Mock;

function renderTablet() {
  return render(
    <MemoryRouter initialEntries={['/visitor-signin?station=1']}>
      <VisitorSignIn />
    </MemoryRouter>
  );
}

function expectFoundryPrimary(button: HTMLElement, tracking: 'tracking-wider' | 'tracking-wide') {
  expect(button.className).toContain('min-h-20');
  expect(button.className).toContain('uppercase');
  expect(button.className).toContain('text-2xl');
  expect(button.className).toContain(tracking);
  expect(button.className).toContain('bg-fd-blue');
  expect(button.className).toContain('border-fd-blue');
  expect(button.className).toContain('text-[var(--color-primary-content)]');
  expect(button.className).not.toContain('werco-navy');
  expect(button.className).not.toContain('text-white');
}

describe('Visitor sign-in primary actions', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedStationLogin.mockResolvedValue({
      token: 'station-token',
      station_label: 'Lobby',
      expires_in: 86400,
    });
    mockedPostSignIn.mockResolvedValue({
      id: 9,
      visitor_name: 'Jane Smith',
      visitor_company: null,
      visitor_phone: null,
      host_name: null,
      host_user_id: null,
      purpose: 'meeting',
      purpose_note: null,
      safety_acknowledged: true,
      status: 'signed_in',
      signed_in_at: '2026-12-17T15:00:00Z',
      signed_out_at: null,
      signin_station_id: 1,
      station_label: 'Lobby',
      entered_by_user_id: null,
    });
  });

  it('paints Unlock with the foundry primary fill and keeps the 80px uppercase target', () => {
    renderTablet();
    const unlock = screen.getByRole('button', { name: 'Unlock' });
    expectFoundryPrimary(unlock, 'tracking-wider');
    expect(screen.getByRole('heading', { name: 'Enter station PIN' }).className).toContain('text-4xl');
  });

  it('paints Done the same way after a sign-in, without shrinking the heading', async () => {
    renderTablet();
    for (const digit of ['1', '2', '3', '4']) {
      fireEvent.click(screen.getByRole('button', { name: digit }));
    }
    fireEvent.click(screen.getByRole('button', { name: 'Unlock' }));
    fireEvent.click(await screen.findByRole('button', { name: /sign in/i }));

    fireEvent.change(screen.getByLabelText(/your name/i), { target: { value: 'Jane Smith' } });
    fireEvent.click(screen.getByRole('button', { name: 'Meeting' }));
    fireEvent.click(screen.getByLabelText(/site safety rules/i));
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }));

    const done = await screen.findByRole('button', { name: 'Done' });
    expectFoundryPrimary(done, 'tracking-wide');
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Signed in' }).className).toContain('text-4xl');
    });
    expect(mockedPostSignIn).toHaveBeenCalledTimes(1);
  });
});
