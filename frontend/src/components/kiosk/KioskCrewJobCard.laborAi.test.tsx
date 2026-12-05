/**
 * KioskCrewJobCard — Labor AI's roster chip: a label from the server's closed vocabulary
 * (`prompt_kind`), never text, and nothing when the server sends none (an older backend too).
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import KioskCrewJobCard, { ROSTER_PROMPT_LABELS } from './KioskCrewJobCard';
import { KioskCrewQueueItem } from './kioskConstants';

const NOW_MS = Date.parse('2026-07-02T17:10:33Z');

const ITEM: KioskCrewQueueItem = {
  operation_id: 31,
  work_order_id: 9,
  work_order_number: 'WO-2026-0142',
  part_number: 'PN-7731',
  part_name: 'Weldment, frame',
  operation_number: '20',
  operation_name: 'Weld',
  work_center_id: 7,
  status: 'in_progress',
  quantity_ordered: 50,
  quantity_complete: 37,
  quantity_scrapped: 0,
  priority: 5,
  due_date: null,
  roster: [
    {
      time_entry_id: 501,
      user_id: 11,
      operator_name: 'Bob T',
      employee_id: 'E011',
      entry_type: 'run',
      clock_in: '2026-07-02T05:00:00Z',
      prompt_kind: 'past_shift_end',
    },
    {
      time_entry_id: 502,
      user_id: 12,
      operator_name: 'Charlie M',
      employee_id: 'E012',
      entry_type: 'run',
      clock_in: '2026-07-02T16:22:00Z',
      prompt_kind: 'superseded_same_machine',
    },
    {
      time_entry_id: 503,
      user_id: 13,
      operator_name: 'Dana K',
      employee_id: 'E013',
      entry_type: 'run',
      clock_in: '2026-07-02T16:30:00Z',
    },
  ],
};

describe('KioskCrewJobCard roster prompt chip', () => {
  it('labels each prompted clock and leaves the rest alone', () => {
    render(<KioskCrewJobCard item={ITEM} nowMs={NOW_MS} onSelect={jest.fn()} />);
    expect(screen.getByTestId('crew-roster-prompt-501')).toHaveTextContent('Past shift');
    expect(screen.getByTestId('crew-roster-prompt-502')).toHaveTextContent('Other job');
    expect(screen.queryByTestId('crew-roster-prompt-503')).not.toBeInTheDocument();
  });

  it('covers the whole roster vocabulary', () => {
    expect(ROSTER_PROMPT_LABELS).toEqual({
      past_shift_end: 'Past shift',
      longer_than_usual: 'Long',
      superseded_same_machine: 'Other job',
    });
  });
});
