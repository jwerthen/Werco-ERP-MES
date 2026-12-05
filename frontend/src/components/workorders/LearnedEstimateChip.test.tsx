import React from 'react';
import { render, screen } from '@testing-library/react';
import { LearnedEstimateChip, learnedChipLabel } from './LearnedEstimateChip';

describe('LearnedEstimateChip', () => {
  it('shows "Learned (n jobs)" with the basis in the tooltip and for screen readers', () => {
    render(
      <LearnedEstimateChip
        operation={{ id: 9, estimate_source: 'learned', estimate_basis: 'CNC 1234 · 304 SS · 0.25 (7 jobs)' }}
      />
    );
    const chip = screen.getByTestId('op-learned-estimate-9');
    expect(chip).toHaveTextContent('Learned (7 jobs)');
    expect(chip).toHaveAttribute('title', 'Estimate filled by Labor AI from CNC 1234 · 304 SS · 0.25 (7 jobs)');
    expect(chip.querySelector('.sr-only')).toHaveTextContent('Estimate filled by Labor AI from CNC 1234');
  });

  it('renders nothing for a manual or unset estimate', () => {
    const { container } = render(
      <LearnedEstimateChip operation={{ id: 9, estimate_source: 'manual', estimate_basis: null }} />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('reads the job count defensively', () => {
    expect(learnedChipLabel('X (1 job)')).toBe('Learned (1 job)');
    expect(learnedChipLabel('no count')).toBe('Learned');
    expect(learnedChipLabel(null)).toBe('Learned');
  });
});
