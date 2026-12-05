/**
 * ClockPromptBanner — the floor's "you may have forgotten to clock out" strips (spec §8.4).
 *
 * Pins the copy table kind by kind, the role per severity, and the two safety rules:
 *  - a STALE clock never offers [Clock out] — the only answers are evidence (I already
 *    stopped / Still working) or Report pieces — and nothing in the stale path calls the
 *    screen's clock-out;
 *  - [Clock out] appears only where the screen can clock that entry out; elsewhere the strip
 *    says where to go instead.
 * And once the operator has said "I already stopped" (operator_stopped_confirmed_at newer than
 * any still-working answer), the strip acknowledges it instead of asking again.
 */
import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import ClockPromptBanner, {
  STOPPED_ACKNOWLEDGEMENT,
  describeClockPrompt,
  formatPromptMinutes,
  operatorStoppedConfirmed,
} from './ClockPromptBanner';
import type { ClockPrompt } from '../../types/laborAi';

const prompt = (overrides: Partial<ClockPrompt> = {}): ClockPrompt => ({
  kind: 'past_shift_end',
  severity: 'warning',
  time_entry_id: 501,
  operation_id: 900,
  clock_in: '2026-11-20T13:05:00Z',
  work_order_number: 'WO-1042',
  unit_number: null,
  operation_number: '20',
  operation_name: 'Bend',
  work_center_id: 4,
  work_center_name: 'Press Brake',
  elapsed_minutes: 545,
  shift_end: '2026-11-20T21:30:00Z',
  expected_minutes: null,
  superseded_by: null,
  stale: false,
  still_working_confirmed_at: null,
  operator_stopped_confirmed_at: null,
  auto_close_at: null,
  can_answer: true,
  ...overrides,
});

const can = () => true;

describe('describeClockPrompt', () => {
  it('past shift end, not stale: Clock out + Still working', () => {
    const d = describeClockPrompt(prompt(), { canClockOut: can });
    expect(d.text).toBe('Still clocked in to WO-1042 · Op 20 Bend since 7:05 AM — your shift ends 3:30 PM.');
    expect(d.buttons.map(b => b.action)).toEqual(['clock_out', 'still_working']);
  });

  it('past shift end, stale: Report pieces + I already stopped + Still working, never Clock out', () => {
    const d = describeClockPrompt(prompt({ stale: true, auto_close_at: '2026-11-21T01:30:00Z' }), {
      canClockOut: can,
      canReportPieces: can,
    });
    expect(d.text).toBe('Still clocked in to WO-1042 · Op 20 Bend since 7:05 AM — your shift ended 3:30 PM.');
    expect(d.note).toBe('Labor AI will close it at 7:30 PM.');
    expect(d.buttons.map(b => b.action)).toEqual(['report_pieces', 'stopped', 'still_working']);
  });

  it('stale without a production flow hides Report pieces', () => {
    const d = describeClockPrompt(prompt({ stale: true }), { canClockOut: can });
    expect(d.buttons.map(b => b.action)).toEqual(['stopped', 'still_working']);
    expect(d.note).toBeNull();
  });

  it('longer than usual', () => {
    const d = describeClockPrompt(
      prompt({ kind: 'longer_than_usual', severity: 'info', elapsed_minutes: 200, expected_minutes: 45 }),
      { canClockOut: can }
    );
    expect(d.text).toBe('Op 20 Bend has been open 3h 20m — it usually takes about 45 min.');
    expect(d.buttons.map(b => b.label)).toEqual(['Clock out', 'Still working']);
  });

  it('superseded on the same machine', () => {
    const d = describeClockPrompt(
      prompt({
        kind: 'superseded_same_machine',
        stale: true,
        superseded_by: { time_entry_id: 502, operation_name: 'Cut', clock_in: '2026-11-20T16:40:00Z' },
      })
    );
    expect(d.text).toBe(
      'You clocked in to Cut at 10:40 AM but are still clocked in to Op 20 Bend on the same machine.'
    );
    expect(d.buttons.map(b => b.label)).toEqual(['I already stopped', 'Still working on both']);
  });

  it('open on closed work offers only I already stopped', () => {
    const d = describeClockPrompt(prompt({ kind: 'open_on_closed_work', can_answer: false }), { canClockOut: can });
    expect(d.text).toBe('Op 20 Bend is finished, but you are still clocked in to it.');
    expect(d.buttons.map(b => b.label)).toEqual(['I already stopped']);
  });

  it('not clocked in has no buttons', () => {
    const d = describeClockPrompt(
      prompt({ kind: 'not_clocked_in', severity: 'info', time_entry_id: null, can_answer: false })
    );
    expect(d.text).toBe("You're not clocked in to anything. Pick a job to start your clock.");
    expect(d.buttons).toEqual([]);
  });

  it('names where to clock out when this screen cannot', () => {
    const d = describeClockPrompt(prompt(), { canClockOut: () => false });
    expect(d.buttons.map(b => b.action)).toEqual(['still_working']);
    expect(d.note).toBe('Clock out at Press Brake or ask a supervisor.');
  });

  it('acknowledges an "I already stopped" answer instead of asking again', () => {
    const answered = { operator_stopped_confirmed_at: '2026-11-21T02:00:00Z' };
    const stale = describeClockPrompt(prompt({ stale: true, auto_close_at: '2026-11-21T03:00:00Z', ...answered }), {
      canClockOut: can,
      canReportPieces: can,
    });
    expect(stale.stoppedAcknowledged).toBe(true);
    expect(stale.note).toBe(STOPPED_ACKNOWLEDGEMENT);
    expect(stale.buttons.map(b => b.action)).toEqual(['report_pieces', 'still_working']);

    // Not stale: [Clock out] would stamp now, after they said they had stopped — not offered.
    const live = describeClockPrompt(prompt(answered), { canClockOut: can });
    expect(live.buttons.map(b => b.action)).toEqual(['still_working']);
    expect(live.note).toBe(STOPPED_ACKNOWLEDGEMENT);

    const closed = describeClockPrompt(prompt({ kind: 'open_on_closed_work', can_answer: false, ...answered }));
    expect(closed.buttons).toEqual([]);
    expect(closed.note).toBe(STOPPED_ACKNOWLEDGEMENT);
  });

  it('a newer still-working answer supersedes the stopped one (the server rule)', () => {
    expect(
      operatorStoppedConfirmed({
        operator_stopped_confirmed_at: '2026-11-21T02:00:00Z',
        still_working_confirmed_at: '2026-11-21T02:30:00Z',
      })
    ).toBe(false);
    expect(
      operatorStoppedConfirmed({
        operator_stopped_confirmed_at: '2026-11-21T02:30:00Z',
        still_working_confirmed_at: '2026-11-21T02:00:00Z',
      })
    ).toBe(true);
    expect(operatorStoppedConfirmed({ operator_stopped_confirmed_at: null, still_working_confirmed_at: null })).toBe(
      false
    );
    const d = describeClockPrompt(
      prompt({
        stale: true,
        operator_stopped_confirmed_at: '2026-11-21T02:00:00Z',
        still_working_confirmed_at: '2026-11-21T02:30:00Z',
      })
    );
    expect(d.stoppedAcknowledged).toBe(false);
    expect(d.buttons.map(b => b.action)).toContain('stopped');
  });

  it('formats minutes', () => {
    expect(formatPromptMinutes(45)).toBe('45 min');
    expect(formatPromptMinutes(120)).toBe('2h');
    expect(formatPromptMinutes(null)).toBe('');
  });
});

describe('ClockPromptBanner', () => {
  it('uses alert for warnings and status for information', () => {
    render(
      <ClockPromptBanner
        prompts={[prompt(), prompt({ kind: 'longer_than_usual', severity: 'info', time_entry_id: 502 })]}
        onAnswer={jest.fn()}
      />
    );
    const strips = screen.getAllByTestId('clock-prompt');
    expect(within(strips[0]).getByRole('alert')).toBeInTheDocument();
    expect(within(strips[1]).getByRole('status')).toBeInTheDocument();
  });

  it('the stale path never calls the clock-out', () => {
    const onClockOut = jest.fn();
    const onAnswer = jest.fn();
    const onReportPieces = jest.fn();
    render(
      <ClockPromptBanner
        prompts={[prompt({ stale: true })]}
        onAnswer={onAnswer}
        onClockOut={onClockOut}
        canClockOut={() => true}
        onReportPieces={onReportPieces}
        canReportPieces={() => true}
      />
    );
    expect(screen.queryByRole('button', { name: /^Clock out/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /^I already stopped/ }));
    fireEvent.click(screen.getByRole('button', { name: /^Still working/ }));
    fireEvent.click(screen.getByRole('button', { name: /^Report pieces/ }));
    expect(onAnswer).toHaveBeenNthCalledWith(1, 501, 'stopped');
    expect(onAnswer).toHaveBeenNthCalledWith(2, 501, 'still_working');
    expect(onReportPieces).toHaveBeenCalledTimes(1);
    expect(onClockOut).not.toHaveBeenCalled();
  });

  it('hides Clock out for a job that is not this screen’s', () => {
    render(
      <ClockPromptBanner prompts={[prompt()]} onAnswer={jest.fn()} onClockOut={jest.fn()} canClockOut={() => false} />
    );
    expect(screen.queryByRole('button', { name: /^Clock out/ })).not.toBeInTheDocument();
    expect(screen.getByTestId('clock-prompt-note')).toHaveTextContent('Clock out at Press Brake or ask a supervisor.');
  });

  it('opens the screen’s clock-out flow from Clock out', () => {
    const onClockOut = jest.fn();
    render(
      <ClockPromptBanner prompts={[prompt()]} onAnswer={jest.fn()} onClockOut={onClockOut} canClockOut={() => true} />
    );
    fireEvent.click(screen.getByRole('button', { name: /^Clock out/ }));
    expect(onClockOut).toHaveBeenCalledWith(expect.objectContaining({ time_entry_id: 501 }));
  });

  it('renders the stopped acknowledgement without the I-already-stopped button', () => {
    const onAnswer = jest.fn();
    render(
      <ClockPromptBanner
        prompts={[prompt({ stale: true, operator_stopped_confirmed_at: '2026-11-21T02:00:00Z' })]}
        onAnswer={onAnswer}
      />
    );
    expect(screen.getByTestId('clock-prompt')).toHaveAttribute('data-stopped', 'true');
    expect(screen.getByTestId('clock-prompt-note')).toHaveTextContent(STOPPED_ACKNOWLEDGEMENT);
    expect(screen.queryByRole('button', { name: /^I already stopped/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /^Still working/ }));
    expect(onAnswer).toHaveBeenCalledWith(501, 'still_working');
  });

  it('disables the answer while it is in flight', () => {
    render(<ClockPromptBanner prompts={[prompt()]} onAnswer={jest.fn()} isPending={() => true} />);
    expect(screen.getByRole('button', { name: /^Still working/ })).toBeDisabled();
  });

  it('renders nothing without prompts', () => {
    const { container } = render(<ClockPromptBanner prompts={[]} onAnswer={jest.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});
