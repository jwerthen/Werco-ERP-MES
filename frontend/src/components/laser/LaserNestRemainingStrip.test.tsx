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

/** Puts the strip's sentinel at `top` px from the viewport top and fires a scroll. */
function scrollSentinelTo(top: number) {
  const sentinel = screen.getByTestId('laser-nest-strip-sentinel');
  jest.spyOn(sentinel, 'getBoundingClientRect').mockReturnValue({ top } as DOMRect);
  act(() => {
    window.dispatchEvent(new Event('scroll'));
  });
}

beforeEach(() => {
  // At rest the strip sits well below the top bar (jsdom has no layout).
  jest.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue({ top: 300 } as DOMRect);
  jest.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => {
    cb(0);
    return 0; // ran synchronously: nothing left pending
  });
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe('LaserNestRemainingStrip', () => {
  it('shows the four totals and the per-sheet rollup, under an h2', () => {
    render(<LaserNestRemainingStrip entries={entries()} />);
    const strip = screen.getByRole('region', { name: 'Laser nests left to cut' });
    expect(within(strip).getByRole('heading', { level: 2, name: 'Laser nests left to cut' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 3, name: 'Left by sheet' })).toBeInTheDocument();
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

  it('pins only the tile row; the per-sheet rollup is outside the sticky element', () => {
    render(<LaserNestRemainingStrip entries={entries()} />);
    const strip = screen.getByTestId('laser-nest-remaining-strip');
    expect(strip.className).toContain('sticky');
    expect(strip.className).toContain('top-14');
    expect(within(strip).queryByRole('heading', { name: 'Left by sheet' })).not.toBeInTheDocument();
  });

  it('does not pin when nothing is left to cut', () => {
    render(<LaserNestRemainingStrip entries={[nestEntry('complete', { planned_runs: 2, completed_runs: 2 })]} />);
    const strip = screen.getByTestId('laser-nest-remaining-strip');
    expect(strip.className).not.toContain('sticky');
    scrollSentinelTo(-500);
    expect(strip).toHaveAttribute('data-stuck', 'false');
  });

  it('collapses to one line once pinned, with a tap-to-expand rollup, and un-pins with hysteresis', () => {
    render(<LaserNestRemainingStrip entries={entries()} />);
    const strip = screen.getByTestId('laser-nest-remaining-strip');
    expect(strip).toHaveAttribute('data-stuck', 'false');

    scrollSentinelTo(40); // scrolled under the 56px top bar
    expect(strip).toHaveAttribute('data-stuck', 'true');
    expect(screen.getByTestId('laser-nest-strip-line')).toHaveTextContent(
      '13 of 26 runs left · 3 nests open · 1 cutting · 1 held'
    );
    // The tiles hide below lg while pinned.
    expect(screen.getByTestId('laser-nest-strip-tiles').className).toContain('hidden lg:grid');

    const toggle = screen.getByRole('button', { name: /show runs left by sheet/i });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');

    // A small bounce (the page shortening as the strip collapses) does not un-pin.
    scrollSentinelTo(70);
    expect(strip).toHaveAttribute('data-stuck', 'true');

    scrollSentinelTo(200);
    expect(strip).toHaveAttribute('data-stuck', 'false');
  });
});
