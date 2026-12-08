/**
 * LaserNestSummary in isolation -- the ONE rendering of a laser nest operation's
 * spec line + CNC# chip, shared by the desktop Operations table and OperationCard.
 *
 * On the work order detail page the Laser Nest Package card is shown whenever any
 * operation carries a nest, so the page always passes `linkToPanel`. The
 * not-a-link branch is therefore unreachable through the page and is pinned here,
 * directly on the shared component the table renders.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import type { LaserNestInfo } from '../../types';
import LaserNestSummary, { laserNestSpecLine } from './LaserNestSummary';

// A full nest record, as the WorkOrderResponse carries it: the file name and the
// run counts are present on purpose, so the tests prove the summary drops them.
const NEST: LaserNestInfo = {
  id: 501,
  nest_name: 'nest-p003',
  cnc_number: '06247',
  cnc_file_name: 'nest-p003.pdf',
  planned_runs: 12,
  completed_runs: 3,
  remaining_runs: 9,
  material: 'A36',
  thickness: '0.250',
  sheet_size: '60 x 144',
  has_document: true,
};

function renderSummary(nest: Partial<LaserNestInfo> = {}, linkToPanel = true, className?: string) {
  return render(<LaserNestSummary nest={{ ...NEST, ...nest }} linkToPanel={linkToPanel} className={className} />);
}

describe('LaserNestSummary', () => {
  it('links the chip to the nest panel by stable nest id', () => {
    renderSummary();
    const chip = screen.getByRole('link', { name: /CNC# 06247/ });
    expect(chip).toHaveAttribute('href', '#nest-501');
    expect(chip).toHaveAttribute('title', 'View nest detail in Laser Nest Package');
    expect(screen.getByTestId('laser-nest-spec').textContent).toBe('A36 · 0.250 · 60 x 144');
  });

  it('renders the same chip as plain text, not a link, when the panel is not on the page', () => {
    const { container } = renderSummary({}, false);
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(container.querySelector('a, [href]')).toBeNull();
    expect(screen.getByText('CNC# 06247')).toHaveClass('font-mono');
    expect(screen.getByTitle('Reference PDF attached')).toBeInTheDocument();
    expect(screen.getByTestId('laser-nest-spec').textContent).toBe('A36 · 0.250 · 60 x 144');
  });

  it.each([true, false])('never shows the file name or a run count (linkToPanel=%s)', linkToPanel => {
    const { container } = renderSummary({}, linkToPanel);
    expect(container).not.toHaveTextContent('nest-p003.pdf');
    expect(container).not.toHaveTextContent('3/12');
    expect(container).not.toHaveTextContent('12');
    expect(container).not.toHaveTextContent(/runs/i);
    expect(container).not.toHaveTextContent('File:');
    expect(container).not.toHaveTextContent('Sheet:');
  });

  it('falls back to the nest name without a CNC#, and drops the paperclip without a document', () => {
    renderSummary({ cnc_number: null, has_document: false });
    const chip = screen.getByRole('link', { name: 'nest-p003' });
    expect(chip).toHaveAttribute('href', '#nest-501');
    expect(chip).not.toHaveTextContent('CNC#');
    expect(screen.queryByTitle('Reference PDF attached')).not.toBeInTheDocument();
  });

  it('skips missing descriptors in the spec line and omits it when there are none', () => {
    const { unmount } = renderSummary({ thickness: null });
    expect(screen.getByTestId('laser-nest-spec').textContent).toBe('A36 · 60 x 144');
    unmount();

    const { container } = renderSummary({ material: null, thickness: null, sheet_size: null });
    // Only the chip remains: no empty spec span, no stray separator.
    expect(container).toHaveTextContent(/^CNC# 06247/);
    expect(container).not.toHaveTextContent('·');
  });

  it('wraps only between descriptors, never inside a dimension like "60 x 144"', () => {
    renderSummary();
    const spec = screen.getByTestId('laser-nest-spec');
    const runs = Array.from(spec.children);
    expect(runs.map(run => run.textContent)).toEqual(['A36', '0.250', '60 x 144']);
    runs.forEach(run => expect(run).toHaveClass('whitespace-nowrap'));
    // The separators are the only breakable whitespace, and they sit between the runs.
    expect(spec).not.toHaveClass('whitespace-nowrap');
    expect(spec.textContent).toBe(laserNestSpecLine(NEST));
  });

  it('applies the caller-supplied className to the wrapper', () => {
    const { container } = renderSummary({}, true, 'mt-1');
    expect(container.firstElementChild).toHaveClass('mt-1');
  });
});
