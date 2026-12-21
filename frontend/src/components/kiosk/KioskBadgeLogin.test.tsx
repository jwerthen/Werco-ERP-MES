import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { HelpProvider } from '../../context/HelpContext';
import HelpDrawer from '../help/HelpDrawer';
import { SCAN_TRAILING_QUIET_MS } from '../../utils/scanBurst';
import KioskBadgeLogin from './KioskBadgeLogin';

jest.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ isAuthenticated: false }),
}));

describe('KioskBadgeLogin', () => {
  it('captures wedge-scanner keystrokes at window level and submits on Enter', async () => {
    const onLogin = jest.fn().mockResolvedValue(undefined);
    render(<KioskBadgeLogin stationLabel="LASER1" onLogin={onLogin} />);

    // A keyboard-wedge badge scanner "types" the id followed by Enter,
    // with no input focused.
    fireEvent.keyDown(window, { key: '4' });
    fireEvent.keyDown(window, { key: '2' });
    fireEvent.keyDown(window, { key: '1' });
    fireEvent.keyDown(window, { key: '7' });
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('4217');

    fireEvent.keyDown(window, { key: 'Enter' });
    await waitFor(() => expect(onLogin).toHaveBeenCalledWith('4217'));
    expect(onLogin).toHaveBeenCalledTimes(1);
  });

  it('supports manual entry via the on-screen number pad', async () => {
    const onLogin = jest.fn().mockResolvedValue(undefined);
    render(<KioskBadgeLogin stationLabel="LASER1" onLogin={onLogin} />);

    fireEvent.click(screen.getByTestId('kiosk-badge-key-9'));
    fireEvent.click(screen.getByTestId('kiosk-badge-key-9'));
    fireEvent.click(screen.getByTestId('kiosk-badge-key-1'));
    fireEvent.click(screen.getByRole('button', { name: /sign in/i }));

    await waitFor(() => expect(onLogin).toHaveBeenCalledWith('991'));
  });

  it('does not type a digit when Enter lands on the focused first keypad key with an empty badge', async () => {
    const onLogin = jest.fn().mockResolvedValue(undefined);
    render(<KioskBadgeLogin stationLabel="LASER1" onLogin={onLogin} />);

    const firstKey = screen.getByTestId('kiosk-badge-key-1');
    firstKey.focus();
    await new Promise((resolve) => setTimeout(resolve, SCAN_TRAILING_QUIET_MS + 20));

    if (fireEvent.keyDown(firstKey, { key: 'Enter' })) {
      fireEvent.click(firstKey);
    }
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('Waiting for Employee ID…');
    expect(onLogin).not.toHaveBeenCalled();

    await new Promise((resolve) => setTimeout(resolve, SCAN_TRAILING_QUIET_MS + 20));
    fireEvent.keyDown(firstKey, { key: 'Enter' });
    expect(onLogin).not.toHaveBeenCalled();
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('Waiting for Employee ID…');
  });

  it('submits a typed badge when Enter lands on the focused keypad key', async () => {
    const onLogin = jest.fn().mockResolvedValue(undefined);
    render(<KioskBadgeLogin stationLabel="LASER1" onLogin={onLogin} />);

    const firstKey = screen.getByTestId('kiosk-badge-key-1');
    firstKey.focus();
    fireEvent.keyDown(firstKey, { key: '4' });
    fireEvent.keyDown(firstKey, { key: '2' });
    fireEvent.keyDown(firstKey, { key: '1' });
    fireEvent.keyDown(firstKey, { key: '7' });
    await new Promise((resolve) => setTimeout(resolve, SCAN_TRAILING_QUIET_MS + 20));
    fireEvent.keyDown(firstKey, { key: 'Enter' });
    await waitFor(() => expect(onLogin).toHaveBeenCalledWith('4217'));
  });

  it('submits a keypad-entered badge when Enter lands on the last tapped key', async () => {
    const onLogin = jest.fn().mockResolvedValue(undefined);
    render(<KioskBadgeLogin stationLabel="LASER1" onLogin={onLogin} />);

    fireEvent.click(screen.getByTestId('kiosk-badge-key-9'));
    fireEvent.click(screen.getByTestId('kiosk-badge-key-9'));
    const lastKey = screen.getByTestId('kiosk-badge-key-1');
    fireEvent.click(lastKey);
    lastKey.focus();
    await new Promise((resolve) => setTimeout(resolve, SCAN_TRAILING_QUIET_MS + 20));
    fireEvent.keyDown(lastKey, { key: 'Enter' });
    await waitFor(() => expect(onLogin).toHaveBeenCalledWith('991'));
  });

  it('submits a wedge scan whose Enter lands on the last tapped keypad key', async () => {
    const onLogin = jest.fn().mockResolvedValue(undefined);
    render(<KioskBadgeLogin stationLabel="LASER1" onLogin={onLogin} />);

    const lastKey = screen.getByTestId('kiosk-badge-key-9');
    fireEvent.click(lastKey);
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('9');

    // Chromium keeps focus on that key. The scanner then types the rest of the
    // badge and its terminating Enter against the focused button.
    fireEvent.keyDown(lastKey, { key: '4' });
    fireEvent.keyDown(lastKey, { key: '2' });
    fireEvent.keyDown(lastKey, { key: 'Enter' });
    await waitFor(() => expect(onLogin).toHaveBeenCalledWith('942'));
  });

  it('shows the backend rejection verbatim and clears for a re-scan', async () => {
    const onLogin = jest.fn().mockRejectedValue({ response: { data: { detail: 'Invalid employee ID' } } });
    render(<KioskBadgeLogin stationLabel="LASER1" onLogin={onLogin} />);

    fireEvent.keyDown(window, { key: '1' });
    fireEvent.keyDown(window, { key: 'Enter' });

    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid employee ID');
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('Waiting for Employee ID…');
  });

  it('ignores keyboard-shortcut chords and IME composition keystrokes', () => {
    const onLogin = jest.fn();
    render(<KioskBadgeLogin stationLabel="LASER1" onLogin={onLogin} />);

    // Ctrl/Cmd/Alt chords (browser/OS shortcuts) must not pollute the buffer.
    fireEvent.keyDown(window, { key: 'r', ctrlKey: true });
    fireEvent.keyDown(window, { key: 'l', metaKey: true });
    fireEvent.keyDown(window, { key: '4', altKey: true });
    // Nor must keystrokes replayed during IME composition.
    fireEvent.keyDown(window, { key: 'a', isComposing: true });
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('Waiting for Employee ID…');

    // A modified Enter is a shortcut too — it must not submit the buffer.
    fireEvent.keyDown(window, { key: '7' });
    fireEvent.keyDown(window, { key: 'Enter', ctrlKey: true });
    expect(onLogin).not.toHaveBeenCalled();
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('7');
  });

  it('does not submit an empty badge', () => {
    const onLogin = jest.fn();
    render(<KioskBadgeLogin stationLabel="LASER1" onLogin={onLogin} />);

    fireEvent.keyDown(window, { key: 'Enter' });
    expect(onLogin).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: /sign in/i })).toBeDisabled();
  });

  it('does not capture a badge scan while Help is open', async () => {
    const onLogin = jest.fn().mockResolvedValue(undefined);
    render(
      <MemoryRouter>
        <HelpProvider>
          <KioskBadgeLogin stationLabel="LASER1" onLogin={onLogin} />
          <HelpDrawer />
        </HelpProvider>
      </MemoryRouter>
    );

    fireEvent.keyDown(window, { key: '4' });
    fireEvent.keyDown(window, { key: '2' });
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('42');

    fireEvent.click(screen.getByTestId('help-button'));
    expect(screen.getByTestId('help-drawer')).toBeInTheDocument();
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('Waiting for Employee ID…');

    fireEvent.keyDown(window, { key: '1' });
    fireEvent.keyDown(window, { key: 'Enter' });
    expect(onLogin).not.toHaveBeenCalled();
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('Waiting for Employee ID…');

    fireEvent.click(screen.getByRole('button', { name: 'Close help drawer' }));
    fireEvent.keyDown(window, { key: '9' });
    fireEvent.keyDown(window, { key: '9' });
    expect(screen.getByTestId('kiosk-badge-display')).toHaveTextContent('99');
  });
});
