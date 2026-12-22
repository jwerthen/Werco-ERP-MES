import React from 'react';
import { render, screen } from '@testing-library/react';
import KioskQueueCard from './KioskQueueCard';
import { KioskQueueItem } from './kioskConstants';

const baseItem: KioskQueueItem = {
  operation_id: 1,
  work_order_id: 10,
  work_order_number: 'WO-1001',
  part_number: 'P-500',
  part_name: 'Bracket',
  operation_number: 20,
  operation_name: 'Laser cut',
  work_center_id: 3,
  status: 'ready',
  quantity_ordered: 50,
  quantity_complete: 0,
  priority: 1,
  due_date: null,
};

describe('KioskQueueCard laser-nest surfacing', () => {
  it('renders the CNC number and runs progress when a nest is present', () => {
    render(
      <KioskQueueCard
        onSelect={jest.fn()}
        item={{
          ...baseItem,
          laser_nest: {
            id: 7,
            nest_name: 'Nest 7',
            cnc_number: '4455',
            cnc_file_name: null,
            planned_runs: 8,
            completed_runs: 3,
            remaining_runs: 5,
            material: 'AL 6061',
            thickness: '0.090"',
            sheet_size: null,
            has_document: true,
          },
        }}
      />
    );

    expect(screen.getByText(/CNC# 4455/)).toBeInTheDocument();
    expect(screen.getByText(/3\/8 runs/)).toBeInTheDocument();
    expect(screen.getByText(/AL 6061/)).toBeInTheDocument();
    // A "PDF" chip flags that a reference drawing is attached.
    expect(screen.getByText('PDF')).toBeInTheDocument();
  });

  it('shows the nest assembly part number when nest_units is present', () => {
    render(
      <KioskQueueCard
        onSelect={jest.fn()}
        item={{
          ...baseItem,
          laser_nest: {
            id: 7,
            nest_name: 'Nest 7',
            cnc_number: '4455',
            cnc_file_name: null,
            planned_runs: 8,
            completed_runs: 3,
            remaining_runs: 5,
            material: 'AL 6061',
            thickness: '0.090"',
            sheet_size: null,
            has_document: true,
            nest_units: [{ part_id: 90, part_number: 'ASM-100', part_name: 'Panel assembly' }],
          },
        }}
      />
    );
    expect(screen.getByText(/ASM-100/)).toBeInTheDocument();
  });

  it('omits the nest block for a non-laser operation', () => {
    render(<KioskQueueCard onSelect={jest.fn()} item={baseItem} />);
    expect(screen.queryByText(/CNC#/)).not.toBeInTheDocument();
  });
});

/**
 * The card's ACCESSIBLE NAME, against the permanently mixed spellings of
 * `operation_number` (legacy rows hold `Op 20`, new rows hold `20`; the mint was
 * fixed forward with no backfill).
 *
 * The visible line has run through `formatOperationLabel` since PR #227. The
 * aria-label interpolated the raw column, so a screen reader announced
 * "operation Op 20" for a legacy row and "operation 20" for its twin — the same
 * operation named two ways on the same card, for the operator least able to
 * cross-check it against the visible text.
 */
describe('KioskQueueCard accessible name', () => {
  const nameOf = (item: Partial<KioskQueueItem>) => {
    const { unmount } = render(<KioskQueueCard onSelect={jest.fn()} item={{ ...baseItem, ...item } as KioskQueueItem} />);
    const label = screen.getByRole('button').getAttribute('aria-label') || '';
    unmount();
    return label;
  };

  it('announces the same operation identically for both stored spellings', () => {
    // `operation_name` is absent, so the number is what names the operation.
    const legacy = nameOf({ operation_number: 'Op 20', operation_name: '' });
    const current = nameOf({ operation_number: '20', operation_name: '' });

    expect(legacy).toBe('Work order WO-1001, operation 20');
    expect(legacy).toBe(current);
    expect(legacy).not.toMatch(/Op\s*20/);
  });

  it('still prefers the operation NAME when the server sends one', () => {
    expect(nameOf({ operation_number: 'Op 20', operation_name: 'Laser cut' })).toBe(
      'Work order WO-1001, operation Laser cut'
    );
  });

  it('announces a laser nest as a nest, matching the visible label', () => {
    // `laser_nest_service` writes `Nest {index}` into this same column.
    expect(nameOf({ operation_number: 'Nest 3', operation_name: '' })).toBe(
      'Work order WO-1001, operation Nest 3'
    );
  });

  it('renders a nest label without an "Op" in front of it', () => {
    render(<KioskQueueCard onSelect={jest.fn()} item={{ ...baseItem, operation_number: 'Nest 3' }} />);
    const card = screen.getByRole('button');
    expect(card).toHaveTextContent('Nest 3');
    expect(card).not.toHaveTextContent(/Op\s*Nest/);
  });
});

/**
 * Dispatch v2 "MOVED UP" chip — the planner moved this job ahead of work it used
 * to follow and the operator has not acknowledged the notice yet. The page owns
 * the acknowledgement; the card only renders what it is handed.
 */
describe('KioskQueueCard moved-up chip', () => {
  it('renders the chip and names it in the card accessible name when movedUp', () => {
    render(<KioskQueueCard onSelect={jest.fn()} item={{ ...baseItem, run_order: 1 }} movedUp />);
    const card = screen.getByRole('button', { name: /WO-1001.*moved up/ });
    expect(screen.getByTestId('kiosk-moved-up-chip')).toHaveTextContent(/moved up/i);
    // It sits beside the run chip — information, never a second rank.
    expect(card).toContainElement(screen.getByTestId('kiosk-run-order-chip'));
  });

  it('renders no chip by default (and keeps the pre-v2 accessible name)', () => {
    render(<KioskQueueCard onSelect={jest.fn()} item={baseItem} />);
    expect(screen.queryByTestId('kiosk-moved-up-chip')).not.toBeInTheDocument();
    expect(screen.getByRole('button')).toHaveAccessibleName('Work order WO-1001, operation Laser cut');
  });

  it('stays an ordinary tap target — the chip changes nothing about starting the job', () => {
    const onSelect = jest.fn();
    render(<KioskQueueCard onSelect={onSelect} item={baseItem} movedUp />);
    screen.getByRole('button').click();
    expect(onSelect).toHaveBeenCalledWith(baseItem);
  });
});

/**
 * The WORK-ORDER start refusal chip (owner ruling 2026-11-05). A READY operation
 * of a draft or on-hold work order stays on `queue` carrying the server's
 * `start_blocked_reason`, so the card has to say so — and say nothing at all on
 * an ordinary row.
 */
describe('KioskQueueCard work-order start refusal chip', () => {
  const ON_HOLD =
    "This work order is on hold — work cannot start until a supervisor resumes it (Resume Work Order on the work order). Resuming or clearing an operation's hold does not lift it.";

  it('renders nothing when the row carries no reason', () => {
    render(<KioskQueueCard onSelect={jest.fn()} item={baseItem} />);
    expect(screen.queryByTestId('kiosk-start-blocked-chip')).not.toBeInTheDocument();
  });

  it('renders nothing for a null reason, even with a work-order status present', () => {
    render(
      <KioskQueueCard
        onSelect={jest.fn()}
        item={{ ...baseItem, work_order_status: 'released', start_blocked_reason: null }}
      />
    );
    expect(screen.queryByTestId('kiosk-start-blocked-chip')).not.toBeInTheDocument();
  });

  it('names a held work order, carries the server text as its title, and stays selectable', () => {
    const onSelect = jest.fn();
    const item = { ...baseItem, work_order_status: 'on_hold', start_blocked_reason: ON_HOLD };
    render(<KioskQueueCard onSelect={onSelect} item={item} />);

    const chip = screen.getByTestId('kiosk-start-blocked-chip');
    expect(chip).toHaveTextContent('WO on hold');
    expect(chip).toHaveAttribute('title', ON_HOLD);
    const card = screen.getByRole('button');
    expect(card).toHaveAccessibleName(/wo on hold$/i);
    card.click();
    expect(onSelect).toHaveBeenCalledWith(item);
  });

  it('names an unreleased work order', () => {
    render(
      <KioskQueueCard
        onSelect={jest.fn()}
        item={{ ...baseItem, work_order_status: 'draft', start_blocked_reason: 'release first' }}
      />
    );
    expect(screen.getByTestId('kiosk-start-blocked-chip')).toHaveTextContent('Not released');
  });

  it('shows the server refusal on the card itself, not only in a title tooltip', () => {
    const item = { ...baseItem, work_order_status: 'on_hold', start_blocked_reason: ON_HOLD };
    render(<KioskQueueCard onSelect={jest.fn()} item={item} />);
    expect(screen.getByTestId('kiosk-job-card-reason')).toHaveTextContent(ON_HOLD);
    expect(screen.getByTestId('kiosk-job-card-reason')).toHaveTextContent(/Resume Work Order/);
  });
});
