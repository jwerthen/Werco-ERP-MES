import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import { HelpProvider, useHelp } from '../../context/HelpContext';
import HelpButton from './HelpButton';
import HelpDrawer from './HelpDrawer';

let mockAuthenticated = true;

jest.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ isAuthenticated: mockAuthenticated }),
}));

function Harness() {
  const { openHelp } = useHelp();
  const navigate = useNavigate();
  return (
    <>
      <HelpButton />
      <button type="button" onClick={() => openHelp('refusals')}>
        Open refusals
      </button>
      <button type="button" onClick={() => navigate('/login')}>
        Go to login
      </button>
      <HelpDrawer />
    </>
  );
}

function renderDrawer(path = '/') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <HelpProvider>
        <Routes>
          <Route path="*" element={<Harness />} />
        </Routes>
      </HelpProvider>
    </MemoryRouter>
  );
}

describe('Help drawer', () => {
  beforeEach(() => {
    mockAuthenticated = true;
  });

  it('opens from the Help button and shows the getting started guide', () => {
    renderDrawer();

    fireEvent.click(screen.getByTestId('help-button'));
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Getting Started' })).toBeInTheDocument();
    expect(screen.getAllByText(/Badge Only/).length).toBeGreaterThan(0);
  });

  it('can open directly on the refusal poster', () => {
    renderDrawer();

    fireEvent.click(screen.getByRole('button', { name: 'Open refusals' }));
    expect(screen.getByRole('heading', { name: 'Five things the system will refuse' })).toBeInTheDocument();
    expect(screen.getByText(/Scrap needs a reason/)).toBeInTheDocument();
  });

  it('closes when the route changes', () => {
    renderDrawer('/shop-floor');

    fireEvent.click(screen.getByTestId('help-button'));
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Go to login' }));
    expect(screen.queryByTestId('help-drawer')).not.toBeInTheDocument();
  });

  it('closes when the session ends', () => {
    function SessionHarness() {
      const [, setTick] = React.useState(0);
      return (
        <>
          <Harness />
          <button
            type="button"
            onClick={() => {
              mockAuthenticated = false;
              setTick(tick => tick + 1);
            }}
          >
            End session
          </button>
        </>
      );
    }

    render(
      <MemoryRouter initialEntries={['/kiosk']}>
        <HelpProvider>
          <SessionHarness />
        </HelpProvider>
      </MemoryRouter>
    );

    fireEvent.click(screen.getByTestId('help-button'));
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'End session' }));
    expect(screen.queryByTestId('help-drawer')).not.toBeInTheDocument();
  });
});
