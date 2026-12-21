/**
 * Unauthorized — smoke test.
 *
 * Pins the restyle's contract: the refusal + role explanation render, and
 * navigation is SPA-only (buttons + navigate(), no raw anchors that would
 * force a full reload). Also pins the W3.2 guidance: the refused page names
 * the required role and who to ask.
 */
import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import Unauthorized from './Unauthorized';

jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ role: 'operator' }),
}));

function renderPage(state?: unknown) {
  return render(
    <MemoryRouter initialEntries={[{ pathname: '/unauthorized', state }]}>
      <Routes>
        <Route path="/" element={<div>DASHBOARD_HOME</div>} />
        <Route path="/unauthorized" element={<Unauthorized />} />
      </Routes>
    </MemoryRouter>
  );
}

describe('Unauthorized', () => {
  it('renders the refusal and the current-role explanation', () => {
    renderPage();
    expect(screen.getByRole('heading', { name: /access denied/i })).toBeInTheDocument();
    expect(screen.getByText(/current role/i)).toBeInTheDocument();

    // Navigation is button + navigate() — no raw anchors on this page.
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('names the required role and who to ask for a refused admin page', () => {
    renderPage({ from: { pathname: '/admin/settings' }, adminOnly: true });
    expect(screen.getByText(/you don't have permission to open admin settings/i)).toBeInTheDocument();
    expect(screen.getByText(/required role/i)).toBeInTheDocument();
    expect(screen.getByText(/platform admin, administrator/i)).toBeInTheDocument();
    expect(screen.getByText(/ask an administrator/i)).toBeInTheDocument();
  });

  it('SPA-navigates to the dashboard from the primary action', () => {
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: /go to dashboard/i }));
    expect(screen.getByText('DASHBOARD_HOME')).toBeInTheDocument();
  });
});
