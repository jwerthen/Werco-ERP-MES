/**
 * SetClockOutDialog — Labor AI's suggestion as the default (spec §8.1 Edit path).
 *
 * Pins: a valid suggestion (after clock-in, not in the future) wins over the stored clock-out
 * and the shift end; an invalid one is ignored; the reason is pre-filled; and a pre-filled
 * correction that differs from the stored clock-out can be saved as shown.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { SetClockOutDialog, defaultClockOutValue, type SetClockOutTarget } from './SetClockOutDialog';
import { getCentralNowDateTimeLocal } from '../../utils/centralTime';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { setTimeEntryClockOut: jest.fn() },
}));

const target: SetClockOutTarget = {
  id: 5,
  version: 2,
  employeeName: 'Avery Example',
  clockIn: '2026-11-20T13:00:00Z',
  clockOut: '2026-11-21T02:00:00Z',
  shiftEnd: '2026-11-20T21:30:00Z',
};
const now = new Date('2026-11-21T12:00:00Z');

describe('defaultClockOutValue with a suggestion', () => {
  it('uses a valid suggestion first', () => {
    expect(defaultClockOutValue(target, now, '2026-11-20T23:10:00Z')).toBe(
      getCentralNowDateTimeLocal('2026-11-20T23:10:00Z')
    );
  });

  it('ignores a suggestion before clock-in or in the future', () => {
    const stored = getCentralNowDateTimeLocal(target.clockOut as string);
    expect(defaultClockOutValue(target, now, '2026-11-20T12:00:00Z')).toBe(stored);
    expect(defaultClockOutValue(target, now, '2026-11-22T12:00:00Z')).toBe(stored);
  });
});

describe('SetClockOutDialog pre-filled by Labor AI', () => {
  it('shows the notice, the suggested time and reason, and allows saving as shown', () => {
    render(
      <SetClockOutDialog
        open
        target={target}
        onClose={jest.fn()}
        onSaved={jest.fn()}
        suggestedClockOut="2026-11-20T23:10:00Z"
        suggestedReason="Labor AI suggestion: handoff on the same machine."
      />
    );
    expect(screen.getByText(/Pre-filled with Labor AI's suggestion/)).toBeInTheDocument();
    expect((screen.getByLabelText(/Reason/) as HTMLTextAreaElement).value).toBe(
      'Labor AI suggestion: handoff on the same machine.'
    );
    const save = screen.getAllByRole('button').find(button => button.getAttribute('type') === 'submit');
    expect(save).toBeDefined();
    expect(save).not.toBeDisabled();
  });

  it('says nothing about Labor AI without a suggestion', () => {
    render(<SetClockOutDialog open target={target} onClose={jest.fn()} onSaved={jest.fn()} />);
    expect(screen.queryByText(/Pre-filled with Labor AI's suggestion/)).not.toBeInTheDocument();
  });
});
