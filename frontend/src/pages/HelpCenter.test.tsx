import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { HelpProvider } from '../context/HelpContext';
import HelpCenter from './HelpCenter';

describe('Help Center', () => {
  it('lists the role guides and renders the selected guide', () => {
    render(
      <MemoryRouter initialEntries={['/help/admin']}>
        <HelpProvider>
          <Routes>
            <Route path="/help/:guideId" element={<HelpCenter />} />
          </Routes>
        </HelpProvider>
      </MemoryRouter>
    );

    expect(screen.getByTestId('help-center')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Help Center' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Administrator & IT' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /Administrator/i })).toBeInTheDocument();
    expect(screen.getAllByText(/Unlock/).length).toBeGreaterThan(0);
    expect(screen.getByRole('heading', { name: 'Roles & permissions' })).toHaveAttribute('id', 'roles--permissions');
  });
});
