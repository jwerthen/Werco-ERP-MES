import React from 'react';
import { render, screen } from '@testing-library/react';
import TourTooltip from './TourTooltip';

jest.mock('../../context/TourContext', () => ({
  __esModule: true,
  useTour: () => ({
    nextStep: jest.fn(),
    prevStep: jest.fn(),
    endTour: jest.fn(),
  }),
}));

const step = {
  target: '[data-tour="sidebar"]',
  title: 'Navigation Sidebar',
  description: 'Access all modules from here.',
};

describe('TourTooltip — instrument panel chrome', () => {
  it('drops the navy gradient for a raised header on a hairline panel', () => {
    render(<TourTooltip step={step} targetRect={null} stepIndex={0} totalSteps={4} />);

    const heading = screen.getByRole('heading', { name: 'Navigation Sidebar' });
    const panel = heading.closest('div.fixed');
    const header = screen.getByText('of 4').parentElement?.parentElement;

    expect(panel).toHaveClass('rounded-lg', 'border', 'border-fd-line', 'bg-fd-panel', 'shadow-md');
    expect(panel?.className).not.toMatch(/rounded-2xl|shadow-2xl|border-slate-700/);
    expect(header).toHaveClass('bg-fd-raised', 'text-fd-ink', 'border-b', 'border-fd-line');
    expect(header?.className).not.toMatch(/bg-gradient|from-werco-navy|to-blue-700/);
    expect(screen.getByRole('button', { name: 'Next' })).toHaveClass('bg-fd-blue');
    expect(screen.getByRole('button', { name: 'Next' }).className).not.toMatch(/werco-navy/);
  });

  it('uses touch-sized navigation targets', () => {
    render(<TourTooltip step={step} targetRect={null} stepIndex={0} totalSteps={4} />);
    expect(screen.getByRole('button', { name: 'Next' })).toHaveClass('min-h-11');
    expect(screen.getByRole('button', { name: 'Close tour' })).toHaveClass('min-h-11');
  });
});
