import React from 'react';
import { render, screen } from '@testing-library/react';
import { LaserNestBadge } from './LaserNestBadge';

describe('LaserNestBadge', () => {
  it('renders the compact Laser Nest label', () => {
    render(<LaserNestBadge />);
    const badge = screen.getByTestId('laser-nest-badge');
    expect(badge).toHaveTextContent('Laser Nest');
    expect(badge).toHaveClass('shrink-0');
  });
});
