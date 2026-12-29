import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import GloveModeToggle, { GLOVE_MODE_STORAGE_KEY, useKioskGloveMode } from './GloveModeToggle';

function Harness() {
  const [gloveMode, toggleGloveMode] = useKioskGloveMode();
  return (
    <div data-testid="root" className={gloveMode ? 'fd-scope-kiosk kiosk-glove-mode' : 'fd-scope-kiosk'}>
      <GloveModeToggle enabled={gloveMode} onToggle={toggleGloveMode} compact />
    </div>
  );
}

describe('GloveModeToggle & useKioskGloveMode', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('defaults OFF, toggles ON with kiosk-glove-mode class, and persists in localStorage', () => {
    render(<Harness />);
    const btn = screen.getByTestId('kiosk-glove-mode-toggle');
    const root = screen.getByTestId('root');

    expect(btn).toHaveAttribute('aria-pressed', 'false');
    expect(root).not.toHaveClass('kiosk-glove-mode');

    fireEvent.click(btn);

    expect(btn).toHaveAttribute('aria-pressed', 'true');
    expect(btn).toHaveTextContent('Glove: ON');
    expect(root).toHaveClass('kiosk-glove-mode');
    expect(window.localStorage.getItem(GLOVE_MODE_STORAGE_KEY)).toBe('1');
  });

  it('hydrates ON state from localStorage on subsequent mount', () => {
    window.localStorage.setItem(GLOVE_MODE_STORAGE_KEY, '1');
    render(<Harness />);
    expect(screen.getByTestId('kiosk-glove-mode-toggle')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('root')).toHaveClass('kiosk-glove-mode');
  });
});
