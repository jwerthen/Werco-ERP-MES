import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { HelpProvider, useHelp } from '../../context/HelpContext';
import HelpButton from './HelpButton';
import HelpDrawer from './HelpDrawer';

function Harness() {
  const { openHelp } = useHelp();
  return (
    <>
      <HelpButton />
      <button type="button" onClick={() => openHelp('refusals')}>
        Open refusals
      </button>
      <HelpDrawer />
    </>
  );
}

describe('Help drawer', () => {
  it('opens from the Help button and shows the getting started guide', () => {
    render(
      <MemoryRouter>
        <HelpProvider>
          <Harness />
        </HelpProvider>
      </MemoryRouter>
    );

    fireEvent.click(screen.getByTestId('help-button'));
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Getting Started' })).toBeInTheDocument();
    expect(screen.getAllByText(/Badge Only/).length).toBeGreaterThan(0);
  });

  it('can open directly on the refusal poster', () => {
    render(
      <MemoryRouter>
        <HelpProvider>
          <Harness />
        </HelpProvider>
      </MemoryRouter>
    );

    fireEvent.click(screen.getByRole('button', { name: 'Open refusals' }));
    expect(screen.getByRole('heading', { name: 'Five things the system will refuse' })).toBeInTheDocument();
    expect(screen.getByText(/Scrap needs a reason/)).toBeInTheDocument();
  });
});
