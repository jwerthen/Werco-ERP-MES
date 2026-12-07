/**
 * LaborAiVerdictCell — the Labor Review "Labor AI" column.
 *
 * Pins: the EFFECTIVE verdict drives the label; the full explanation is always available to a
 * screen reader (sr-only) while the visible line is truncated, and Show more is a real
 * aria-expanded button; the suggestion line and the who-did-what chips; "—" with nothing to say.
 */
import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { LaborAiVerdictCell, verdictSummary } from './LaborAiVerdictCell';
import type { LaborAiAssessment } from '../../types/laborAi';

const assessment = (overrides: Partial<LaborAiAssessment> = {}): LaborAiAssessment => ({
  verdict: 'auto_closable',
  effective_verdict: 'needs_review',
  reasons: ['past_shift_end'],
  explanation: 'Still open 3h after the shift ended.',
  confidence: 0.9,
  suggested_clock_out: null,
  suggestion_action: null,
  one_click: false,
  anchor: null,
  lower_bound: null,
  upper_bound: null,
  expected_hours: null,
  standard: null,
  action_due_at: null,
  will_act_automatically: false,
  closed_by_labor_ai: false,
  approved_by_labor_ai: false,
  ...overrides,
});

describe('LaborAiVerdictCell', () => {
  it('labels the effective verdict, not the raw one', () => {
    render(<LaborAiVerdictCell entry={{ id: 1, labor_ai: assessment() }} />);
    expect(screen.getByText('Needs you')).toBeInTheDocument();
    expect(screen.queryByText('Will close')).not.toBeInTheDocument();
  });

  it('keeps the full explanation for screen readers and expands with aria-expanded', () => {
    render(<LaborAiVerdictCell entry={{ id: 1, labor_ai: assessment() }} />);
    const toggle = screen.getByRole('button', { name: /Show more/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    // Visible truncated copy is aria-hidden; the sr-only copy carries the text.
    expect(screen.getAllByText('Still open 3h after the shift ended.')).toHaveLength(2);
    fireEvent.click(toggle);
    expect(screen.getByRole('button', { name: /Show less/ })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getAllByText('Still open 3h after the shift ended.')).toHaveLength(1);
  });

  it('shows the whole per-sheet math on Show more (owner ruling A)', () => {
    // The server's usual-rate template: the entry's own math, then the nest's usual rate with
    // its tally. Truncation must never be the only rendering of the figures.
    const math =
      '1.7 h for 4 sheets = 25 min/sheet; nest CNC 1234 on Laser North usually runs 6.5 min/sheet ' +
      '(3 jobs, 22 sheets). Longer than usual (at most 0.9 h expected). Suggest ending it at 2:10 PM.';
    render(
      <LaborAiVerdictCell
        entry={{ id: 4, labor_ai: assessment({ reasons: ['above_learned_band'], explanation: math }) }}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: /Show more/ }));
    const expanded = screen.getByText(math);
    expect(expanded.tagName).toBe('P');
    expect(expanded).not.toHaveClass('truncate');
    expect(expanded).toHaveTextContent('25 min/sheet');
    expect(expanded).toHaveTextContent('(3 jobs, 22 sheets)');
  });

  it('shows the suggested clock-out and when Labor AI will act', () => {
    render(
      <LaborAiVerdictCell
        entry={{
          id: 7,
          labor_ai: assessment({
            effective_verdict: 'auto_closable',
            suggested_clock_out: '2026-11-20T23:10:00Z',
            suggestion_action: 'close',
            will_act_automatically: true,
            action_due_at: '2026-11-21T03:30:00Z',
          }),
        }}
      />
    );
    expect(screen.getByText('Will close')).toBeInTheDocument();
    expect(screen.getByTestId('labor-ai-suggested-7')).toHaveTextContent('Suggested clock-out:');
    expect(screen.getByText(/Labor AI acts/)).toBeInTheDocument();
  });

  it('shows the who-did-what chips from the entry sources', () => {
    render(
      <LaborAiVerdictCell
        entry={{ id: 2, labor_ai: null, clock_out_source: 'labor_ai', approval_source: 'labor_ai' }}
      />
    );
    expect(screen.getByText('Closed by Labor AI (estimated)')).toBeInTheDocument();
    expect(screen.getByText('Approved by Labor AI')).toBeInTheDocument();
  });

  it('renders a dash with nothing to say', () => {
    render(<LaborAiVerdictCell entry={{ id: 3, labor_ai: null }} />);
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('summarizes for CSV', () => {
    expect(verdictSummary(assessment())).toBe('Needs you — Still open 3h after the shift ended.');
    expect(verdictSummary(null)).toBe('');
  });
});
