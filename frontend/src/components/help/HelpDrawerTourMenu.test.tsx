/**
 * Opening Help from Help & Tours focuses "Open Help Center", then that menu
 * item unmounts. Closing the drawer must restore the Help & Tours trigger.
 */

import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { HelpProvider, useHelp } from '../../context/HelpContext';
import TourMenu from '../Tour/TourMenu';
import HelpDrawer from './HelpDrawer';

jest.mock('../../context/TourContext', () => ({
  __esModule: true,
  useTour: () => ({
    startTour: jest.fn(),
    isTourComplete: () => false,
    resetAllTours: jest.fn(),
    isActive: false,
  }),
}));

jest.mock('../../context/AuthContext', () => ({
  __esModule: true,
  useAuth: () => ({
    isAuthenticated: true,
    user: { role: 'operator', first_name: 'Rosa' },
  }),
}));

jest.mock('../../context/KeyboardShortcutsContext', () => ({
  __esModule: true,
  useKeyboardShortcutsContext: () => ({ showHelp: jest.fn() }),
}));

jest.mock('../../hooks/usePermissions', () => ({
  __esModule: true,
  usePermissions: () => ({ role: 'operator', isSuperuser: false }),
}));

jest.mock('../../data/tours', () => ({
  __esModule: true,
  getToursForRole: () => [],
  getHelpTipsForRole: () => [],
  getTour: () => undefined,
}));

describe('Help drawer opened from Help & Tours', () => {
  let offsetParentDescriptor: PropertyDescriptor | undefined;

  beforeEach(() => {
    offsetParentDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetParent');
    Object.defineProperty(HTMLElement.prototype, 'offsetParent', {
      configurable: true,
      get(this: HTMLElement) {
        return this.isConnected ? document.body : null;
      },
    });
  });

  afterEach(() => {
    if (offsetParentDescriptor) {
      Object.defineProperty(HTMLElement.prototype, 'offsetParent', offsetParentDescriptor);
    } else {
      delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetParent;
    }
  });

  it('restores focus to the Help & Tours trigger when the drawer closes', () => {
    render(
      <MemoryRouter>
        <HelpProvider>
          <TourMenu />
          <HelpDrawer />
        </HelpProvider>
      </MemoryRouter>
    );

    const trigger = screen.getByRole('button', { name: 'Help & Tours' });
    fireEvent.click(trigger);

    const openHelpItem = screen.getByRole('button', { name: 'Open Help Center' });
    openHelpItem.focus();
    expect(document.activeElement).toBe(openHelpItem);

    fireEvent.click(openHelpItem);
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open Help Center' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Close help drawer' }));
    expect(screen.queryByTestId('help-drawer')).not.toBeInTheDocument();
    expect(document.activeElement).toBe(trigger);
  });

  it('does not move focus to Help & Tours when navigation closes Help opened from another control', () => {
    function NavigationHarness() {
      const { openHelp } = useHelp();
      const navigate = useNavigate();
      const location = useLocation();
      return (
        <>
          {location.pathname !== '/login' && (
            <button type="button" onClick={() => openHelp()}>
              Open from page
            </button>
          )}
          <button type="button" onClick={() => navigate('/login')}>
            Go to login
          </button>
          <TourMenu />
          <HelpDrawer />
        </>
      );
    }

    render(
      <MemoryRouter initialEntries={['/help']}>
        <HelpProvider>
          <Routes>
            <Route path="*" element={<NavigationHarness />} />
          </Routes>
        </HelpProvider>
      </MemoryRouter>
    );

    const pageOpener = screen.getByRole('button', { name: 'Open from page' });
    pageOpener.focus();
    fireEvent.click(pageOpener);
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Go to login' }));
    expect(screen.queryByTestId('help-drawer')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open from page' })).not.toBeInTheDocument();
    expect(document.activeElement).not.toBe(screen.getByRole('button', { name: 'Help & Tours' }));
  });
});
