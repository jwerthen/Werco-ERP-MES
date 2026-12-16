import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import LaserNestRemainingStrip from './LaserNestRemainingStrip';
import { nestEntry } from '../../test-utils/laserNestFixtures';

const entries = () => [
  nestEntry('in_progress', { planned_runs: 10, completed_runs: 4 }),
  nestEntry('ready', { planned_runs: 5, material: '304 SS', thickness: '0.125', sheet_size: '96 x 48' }),
  nestEntry('on_hold', { planned_runs: 3, completed_runs: 1 }),
  nestEntry('complete', { planned_runs: 8, completed_runs: 8 }),
];

function tile(label: string) {
  return screen.getByText(label).parentElement as HTMLElement;
}

afterEach(() => {
  jest.restoreAllMocks();
  Object.defineProperty(window, 'scrollY', { value: 0, configurable: true });
});

describe('LaserNestRemainingStrip', () => {
  it('shows the four totals and the per-sheet rollup', () => {
    render(<LaserNestRemainingStrip entries={entries()} />);
    const strip = screen.getByRole('region', { name: 'Laser nests left to cut' });
    expect(strip.className).toContain('sticky');
    expect(strip.className).toContain('top-14');
    expect(tile('Runs left')).toHaveTextContent('13/ 26');
    expect(tile('Nests open')).toHaveTextContent('3/ 4');
    expect(tile('Cutting now')).toHaveTextContent('1');
    expect(tile('On hold')).toHaveTextContent('1');

    const sheets = within(screen.getByRole('list', { name: 'Runs left by sheet' })).getAllByRole('listitem');
    expect(sheets.map(li => li.textContent)).toEqual([
      'A36 · 0.250 · 120 x 608 runs2 nests',
      '304 SS · 0.125 · 96 x 485 runs1 nest',
    ]);
  });

  it('collapses to one line once pinned, with a tap-to-expand rollup', () => {
    render(<LaserNestRemainingStrip entries={entries()} />);
    const strip = screen.getByTestId('laser-nest-remaining-strip');
    expect(strip).toHaveAttribute('data-stuck', 'false');

    // Pinned: the page has scrolled and the strip sits at the 56px top bar.
    jest.spyOn(strip, 'getBoundingClientRect').mockReturnValue({ top: 56 } as DOMRect);
    jest.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => {
      cb(0);
      return 0; // ran synchronously: nothing left pending
    });
    Object.defineProperty(window, 'scrollY', { value: 400, configurable: true });
    act(() => {
      window.dispatchEvent(new Event('scroll'));
    });
    expect(strip).toHaveAttribute('data-stuck', 'true');
    expect(screen.getByTestId('laser-nest-strip-line')).toHaveTextContent(
      '13 of 26 runs left · 3 nests open · 1 cutting · 1 held'
    );
    // The full strip is hidden below lg while pinned.
    expect(screen.getByTestId('laser-nest-strip-full').className).toContain('hidden lg:block');

    const toggle = screen.getByRole('button', { name: /show runs left by sheet/i });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');

    Object.defineProperty(window, 'scrollY', { value: 0, configurable: true });
    act(() => {
      window.dispatchEvent(new Event('scroll'));
    });
    expect(strip).toHaveAttribute('data-stuck', 'false');
  });
});
