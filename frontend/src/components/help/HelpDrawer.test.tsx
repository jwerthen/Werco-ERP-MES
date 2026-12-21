import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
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
  const location = useLocation();
  return (
    <>
      <HelpButton />
      <button type="button" onClick={() => openHelp('refusals')}>
        Open refusals
      </button>
      <button type="button" onClick={() => navigate('/login')}>
        Go to login
      </button>
      <button
        type="button"
        onClick={() => navigate({ pathname: location.pathname, search: '?id=1' })}
      >
        Update query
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
    expect(screen.getAllByText(/Employee ID/).length).toBeGreaterThan(0);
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

  it('stays open when the same page rewrites its query string', () => {
    renderDrawer('/bom');

    fireEvent.click(screen.getByTestId('help-button'));
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Update query' }));
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();
  });

  it('closes on Escape when no higher overlay is open', () => {
    renderDrawer();

    fireEvent.click(screen.getByTestId('help-button'));
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('help-drawer')).not.toBeInTheDocument();
  });

  it('does not close on Escape after another handler already prevented it', () => {
    renderDrawer();

    const swallow = (event: KeyboardEvent) => {
      if (event.key === 'Escape') event.preventDefault();
    };
    window.addEventListener('keydown', swallow, true);
    fireEvent.click(screen.getByTestId('help-button'));
    fireEvent.keyDown(window, { key: 'Escape' });
    window.removeEventListener('keydown', swallow, true);

    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();
  });

  it('does not close on Escape while a higher overlay dialog is open', () => {
    renderDrawer();

    fireEvent.click(screen.getByTestId('help-button'));
    const overlay = document.createElement('div');
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-label', 'Search');
    overlay.style.zIndex = '80';
    document.body.appendChild(overlay);

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();

    overlay.remove();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('help-drawer')).not.toBeInTheDocument();
  });

  it('closes on Escape when a dialog is open behind the drawer', () => {
    renderDrawer();

    fireEvent.click(screen.getByTestId('help-button'));
    const behind = document.createElement('div');
    behind.setAttribute('role', 'dialog');
    behind.setAttribute('aria-label', 'Notifications');
    behind.style.zIndex = '30';
    document.body.insertBefore(behind, document.body.firstChild);

    fireEvent.keyDown(window, { key: 'Escape' });
    behind.remove();
    expect(screen.queryByTestId('help-drawer')).not.toBeInTheDocument();
  });

  it('still closes on Escape when a closed dialog stays mounted but hidden', () => {
    renderDrawer();

    fireEvent.click(screen.getByTestId('help-button'));
    const hidden = document.createElement('aside');
    hidden.setAttribute('role', 'dialog');
    hidden.setAttribute('aria-hidden', 'true');
    hidden.hidden = true;
    document.body.appendChild(hidden);

    fireEvent.keyDown(window, { key: 'Escape' });
    hidden.remove();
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

  describe('focus management', () => {
    // jsdom does no layout, so HTMLElement.offsetParent is always null — which
    // makes the drawer's visibility filter treat every control as hidden.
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

    it('moves focus into the drawer and keeps Tab inside it', () => {
      renderDrawer();
      const helpButton = screen.getByTestId('help-button');
      helpButton.focus();
      fireEvent.click(helpButton);

      const dialog = screen.getByRole('dialog');
      expect(dialog.contains(document.activeElement)).toBe(true);

      const focusable = Array.from(
        dialog.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'
        )
      ).filter(el => el.offsetParent !== null || el === document.activeElement);
      expect(focusable.length).toBeGreaterThan(1);
      const first = focusable[0];
      const last = focusable[focusable.length - 1];

      last.focus();
      fireEvent.keyDown(document, { key: 'Tab' });
      expect(document.activeElement).toBe(first);

      first.focus();
      fireEvent.keyDown(document, { key: 'Tab', shiftKey: true });
      expect(document.activeElement).toBe(last);
    });

    it('restores focus to the Help button when the drawer closes', () => {
      renderDrawer();
      const helpButton = screen.getByTestId('help-button');
      helpButton.focus();
      fireEvent.click(helpButton);
      expect(screen.getByRole('dialog').contains(document.activeElement)).toBe(true);

      fireEvent.click(screen.getByRole('button', { name: 'Close help drawer' }));
      expect(screen.queryByTestId('help-drawer')).not.toBeInTheDocument();
      expect(document.activeElement).toBe(helpButton);
    });
  });
});
