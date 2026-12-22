/**
 * LaserNestSummary in isolation -- the ONE rendering of a laser nest operation's
 * spec line + CNC# chip, shared by the desktop Operations table and OperationCard.
 *
 * The chip is the nest's PDF button whenever a reference PDF is attached: it hands
 * the nest id to the page's viewer callback. Without one it is a quiet cross-link
 * to the Laser Nest Package card (where Attach PDF is), or plain text when that
 * card is not on the page. On the work order detail page the package card is shown
 * whenever any operation carries a nest, so the plain-text branch is unreachable
 * through the page and is pinned here.
 *
 * The CNC file name is shown nowhere (owner decision): the PDF is reached through
 * the button, never by name.
 */

import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import type { LaserNestInfo } from '../../types';
import LaserNestSummary, { laserNestSpecLine } from './LaserNestSummary';

// A full nest record, as the WorkOrderResponse carries it: the file name and the
// run counts are present on purpose, so the tests prove the summary drops them.
const NEST: LaserNestInfo = {
  id: 501,
  nest_name: 'nest-p003',
  cnc_number: '06247',
  cnc_file_name: 'nest-p003.pdf',
  document_file_name: 'nest-p003-print.pdf',
  planned_runs: 12,
  completed_runs: 3,
  remaining_runs: 9,
  material: 'A36',
  thickness: '0.250',
  sheet_size: '60 x 144',
  has_document: true,
};

function renderSummary(
  nest: Partial<LaserNestInfo> = {},
  linkToPanel = true,
  className?: string,
  onViewPdf: (nestId: number) => void = jest.fn()
) {
  return render(
    <LaserNestSummary
      nest={{ ...NEST, ...nest }}
      linkToPanel={linkToPanel}
      onViewPdf={onViewPdf}
      className={className}
    />
  );
}

describe('LaserNestSummary', () => {
  it.each([true, false])(
    'renders the chip as a button that opens the nest PDF when one is attached (linkToPanel=%s)',
    linkToPanel => {
      const onViewPdf = jest.fn();
      const { container } = renderSummary({}, linkToPanel, undefined, onViewPdf);
      const chip = screen.getByRole('button', { name: 'View PDF for CNC# 06247' });
      expect(chip).toHaveAttribute('type', 'button');
      expect(chip).toHaveAttribute('aria-haspopup', 'dialog');
      expect(chip).toHaveAttribute('title', 'View nest PDF');
      expect(chip).toHaveTextContent(/^CNC# 06247$/);
      expect(chip.querySelector('svg')).not.toBeNull();
      // A button, never a link: the PDF opens in the page's viewer, not by navigation.
      expect(screen.queryByRole('link')).not.toBeInTheDocument();
      expect(container.querySelector('a, [href]')).toBeNull();
      expect(onViewPdf).not.toHaveBeenCalled();
      fireEvent.click(chip);
      expect(onViewPdf).toHaveBeenCalledTimes(1);
      expect(onViewPdf).toHaveBeenCalledWith(501);
      expect(screen.getByTestId('laser-nest-spec').textContent).toBe('A36 · 0.250 · 60 x 144');
    }
  );

  it('names the PDF button by the nest name when there is no CNC#', () => {
    const onViewPdf = jest.fn();
    renderSummary({ cnc_number: null }, true, undefined, onViewPdf);
    const chip = screen.getByRole('button', { name: 'View PDF for nest-p003' });
    expect(chip).toHaveTextContent(/^nest-p003$/);
    expect(chip).not.toHaveTextContent('CNC#');
    fireEvent.click(chip);
    expect(onViewPdf).toHaveBeenCalledWith(501);
  });

  it('links a chip without a PDF to the nest panel by stable nest id, with no file icon', () => {
    renderSummary({ has_document: false });
    const chip = screen.getByRole('link', { name: 'CNC# 06247' });
    expect(chip).toHaveAttribute('href', '#nest-501');
    expect(chip).toHaveAttribute('title', 'View nest detail in Laser Nest Package');
    expect(chip.querySelector('svg')).toBeNull();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('renders a chip without a PDF as plain text when the panel is not on the page', () => {
    const { container } = renderSummary({ has_document: false }, false);
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(container.querySelector('a, [href], button, svg')).toBeNull();
    expect(screen.getByText('CNC# 06247')).toHaveClass('font-mono');
    expect(screen.getByTestId('laser-nest-spec').textContent).toBe('A36 · 0.250 · 60 x 144');
  });

  it('falls back to the nest name in a link chip without a CNC# or a PDF', () => {
    renderSummary({ cnc_number: null, has_document: false });
    const chip = screen.getByRole('link', { name: 'nest-p003' });
    expect(chip).toHaveAttribute('href', '#nest-501');
    expect(chip).not.toHaveTextContent('CNC#');
  });

  it.each([
    [true, true],
    [true, false],
    [false, true],
    [false, false],
  ])('never shows a file name or a run count (has_document=%s, linkToPanel=%s)', (hasDocument, linkToPanel) => {
    const { container } = renderSummary({ has_document: hasDocument }, linkToPanel);
    expect(container.innerHTML).not.toContain('nest-p003.pdf');
    expect(container.innerHTML).not.toContain('nest-p003-print.pdf');
    expect(container).not.toHaveTextContent('3/12');
    expect(container).not.toHaveTextContent('12');
    expect(container).not.toHaveTextContent(/runs/i);
    expect(container).not.toHaveTextContent('File:');
    expect(container).not.toHaveTextContent('Sheet:');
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

  it('shows the nest assembly chip when nest_units is present', () => {
    renderSummary({
      nest_units: [{ part_id: 90, part_number: 'ASM-100', part_name: 'Panel assembly' }],
    });
    expect(screen.getByTestId('nest-unit-chip')).toHaveTextContent('ASM-100');
  });
});
