/**
 * PartChangeSummaryCard — the Overview counts read from `status_counts`. Each count is a button
 * that opens the Change Log tab filtered to exactly the statuses it counted.
 */
import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { PartChangeSummaryCard } from './PartChangeSummaryCard';

describe('PartChangeSummaryCard', () => {
  it('counts open suggestions and unverified changes, and opens the matching filter', () => {
    const onOpen = jest.fn();
    render(
      <PartChangeSummaryCard
        counts={{ open: 2, under_review: 1, recorded: 4, verified: 9, implemented: 3 }}
        onOpen={onOpen}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: 'Open suggestions: 3' }));
    expect(onOpen).toHaveBeenLastCalledWith(['open', 'under_review']);
    fireEvent.click(screen.getByRole('button', { name: 'Changes awaiting verification: 4' }));
    expect(onOpen).toHaveBeenLastCalledWith(['recorded']);
  });

  it('shows Need re-confirmation only when there is at least one', () => {
    const { rerender } = render(<PartChangeSummaryCard counts={{ recorded: 1 }} onOpen={jest.fn()} />);
    expect(screen.queryByRole('button', { name: /need re-confirmation/i })).not.toBeInTheDocument();

    const onOpen = jest.fn();
    rerender(<PartChangeSummaryCard counts={{ needs_reconfirmation: 2 }} onOpen={onOpen} />);
    fireEvent.click(screen.getByRole('button', { name: 'Need re-confirmation: 2' }));
    expect(onOpen).toHaveBeenCalledWith(['needs_reconfirmation']);
  });

  it('zero counts still render (an empty log is not an error)', () => {
    render(<PartChangeSummaryCard counts={{}} onOpen={jest.fn()} />);
    expect(screen.getByRole('button', { name: 'Open suggestions: 0' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Changes awaiting verification: 0' })).toBeInTheDocument();
  });

  it('loading and failed reads say so instead of showing zeros', () => {
    const { rerender } = render(<PartChangeSummaryCard counts={null} onOpen={jest.fn()} />);
    expect(screen.getByRole('status')).toHaveTextContent(/loading/i);
    expect(screen.queryByRole('button')).not.toBeInTheDocument();

    rerender(<PartChangeSummaryCard counts={null} error onOpen={jest.fn()} />);
    expect(screen.getByText(/counts are unavailable/i)).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });
});
