/**
 * Unit Change Log PR 5b — the floor "Changed — verify" badge (D19). The flags are server-composed
 * and carry label + title only (owner decision Q4); the chip and list must never invent text, and
 * must render NOTHING for a job with no flags (most jobs), so an unflagged card is unchanged.
 * Fictitious data only.
 */
import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { KioskChangedChip, KioskChangeList, changeFlagLine } from './KioskChangedChip';
import KioskQueueCard from './KioskQueueCard';
import KioskCrewJobCard from './KioskCrewJobCard';
import KioskHeldCard from './KioskHeldCard';
import type { FloorChangeFlag } from '../../types/partChange';
import type { KioskCrewQueueItem, KioskQueueItem } from './kioskConstants';

const FLAG: FloorChangeFlag = {
  entry_id: 41,
  label: 'CL-0041',
  title: 'Widen slot on item 3',
  scope: 'all_units',
  find_number: '3',
  component_part_number: 'ZZ-200-TEST-B',
  recorded_on: '2026-12-01',
};
const FLAG_2: FloorChangeFlag = { entry_id: 42, label: 'CL-0042', title: null };

const ROW: KioskQueueItem = {
  operation_id: 31,
  work_order_id: 9,
  work_order_number: 'WO-ZZ-0001',
  unit_number: 'TU-1000-A',
  part_number: 'ZZ-100-TEST-A',
  part_name: 'Test frame',
  operation_number: '20',
  operation_name: 'Weld out',
  work_center_id: 7,
  status: 'ready',
  quantity_ordered: 1,
  quantity_complete: 0,
  priority: 5,
  due_date: null,
};

describe('KioskChangedChip', () => {
  it.each([[undefined], [null], [[]]])('renders nothing for %p', changes => {
    const { container } = render(<KioskChangedChip changes={changes as FloorChangeFlag[] | null | undefined} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('names each flag by label and title, and counts more than one', () => {
    render(<KioskChangedChip changes={[FLAG, FLAG_2]} />);
    const chip = screen.getByTestId('kiosk-changed-chip');
    expect(chip).toHaveTextContent('Changed ×2 — verify');
    expect(chip).toHaveAttribute('title', 'CL-0041 · Widen slot on item 3\nCL-0042');
  });

  it('formats a title-less flag as its label alone', () => {
    expect(changeFlagLine(FLAG_2)).toBe('CL-0042');
  });
});

describe('KioskChangeList', () => {
  it('lists label, title, find # and component — and offers no verify without onVerify', () => {
    render(<KioskChangeList changes={[FLAG]} hint="Ask a Supervisor." />);
    const list = screen.getByTestId('kiosk-change-list');
    expect(list).toHaveTextContent('CL-0041');
    expect(list).toHaveTextContent('Widen slot on item 3');
    expect(list).toHaveTextContent('Item 3 · Component ZZ-200-TEST-B');
    expect(list).toHaveTextContent('Ask a Supervisor.');
    expect(screen.queryByRole('button', { name: /verify/i })).not.toBeInTheDocument();
  });

  it('offers "Verify on this unit" per flag when the host allows it', () => {
    const onVerify = jest.fn();
    render(<KioskChangeList changes={[FLAG, FLAG_2]} onVerify={onVerify} />);
    fireEvent.click(screen.getByRole('button', { name: 'Verify CL-0042 on this unit' }));
    expect(onVerify).toHaveBeenCalledWith(FLAG_2);
  });

  it('renders nothing for an unflagged job', () => {
    const { container } = render(<KioskChangeList changes={[]} onVerify={jest.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('the chip on every floor card', () => {
  it('rides the kiosk queue card and its accessible name', () => {
    render(<KioskQueueCard item={{ ...ROW, engineering_changes: [FLAG] }} onSelect={jest.fn()} />);
    expect(screen.getByTestId('kiosk-changed-chip')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /changed, verify/i })).toBeInTheDocument();
  });

  it('is absent from an unflagged queue card', () => {
    render(<KioskQueueCard item={ROW} onSelect={jest.fn()} />);
    expect(screen.queryByTestId('kiosk-changed-chip')).not.toBeInTheDocument();
  });

  it('rides the crew job card', () => {
    const crewRow = { ...ROW, roster: [], engineering_changes: [FLAG] } as unknown as KioskCrewQueueItem;
    render(<KioskCrewJobCard item={crewRow} nowMs={Date.now()} onSelect={jest.fn()} />);
    expect(screen.getByTestId('kiosk-changed-chip')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /changed, verify/i })).toBeInTheDocument();
  });

  it('rides the held card', () => {
    render(
      <KioskHeldCard
        item={{ ...ROW, status: 'on_hold', startable: false, hold: null, engineering_changes: [FLAG] }}
        onResume={jest.fn()}
      />
    );
    expect(screen.getByTestId('kiosk-changed-chip')).toBeInTheDocument();
  });
});

// ── PR 13: old-revision flags ─────────────────────────────────────────────────────────────────
describe('PR 13: a needs_reconfirmation flag on an old-revision job', () => {
  const OLD: FloorChangeFlag = {
    entry_id: 51,
    label: 'CL-0051',
    title: 'Move tab 2 in',
    status: 'needs_reconfirmation',
    revision: 'A',
  };
  const RECORDED: FloorChangeFlag = { ...FLAG, status: 'recorded', revision: 'B' };

  it('reads "changed — verify (rev A job)" on the chip and in its line', () => {
    render(<KioskChangedChip changes={[OLD]} />);
    const chip = screen.getByTestId('kiosk-changed-chip');
    expect(chip).toHaveTextContent('Changed — verify (rev A job)');
    expect(chip).toHaveAttribute('title', 'CL-0051 · Move tab 2 in (rev A job)');
  });

  it('keeps today’s wording for a recorded flag and for a flag with no status (older API)', () => {
    const { unmount } = render(<KioskChangedChip changes={[RECORDED]} />);
    expect(screen.getByTestId('kiosk-changed-chip')).toHaveTextContent(/^Changed — verify$/);
    unmount();
    render(<KioskChangedChip changes={[FLAG]} />);
    expect(screen.getByTestId('kiosk-changed-chip')).toHaveTextContent(/^Changed — verify$/);
    expect(changeFlagLine(FLAG)).toBe('CL-0041 · Widen slot on item 3');
  });

  it('a mixed set keeps the plain chip; each line still says which is which', () => {
    render(<KioskChangedChip changes={[RECORDED, OLD]} />);
    const chip = screen.getByTestId('kiosk-changed-chip');
    expect(chip).toHaveTextContent(/^Changed ×2 — verify$/);
    expect(chip).toHaveAttribute('title', 'CL-0041 · Widen slot on item 3\nCL-0051 · Move tab 2 in (rev A job)');
  });

  it('falls back to "old-revision job" when the entry carries no revision label', () => {
    expect(changeFlagLine({ ...OLD, revision: null })).toBe('CL-0051 · Move tab 2 in (old-revision job)');
  });

  it('the list explains the old-revision case and still offers verify', () => {
    const onVerify = jest.fn();
    render(<KioskChangeList changes={[OLD, RECORDED]} onVerify={onVerify} />);
    const notes = screen.getAllByTestId('kiosk-change-old-revision');
    expect(notes).toHaveLength(1);
    expect(notes[0]).toHaveTextContent(
      'Recorded at rev A. Engineering is re-confirming it for the new revision; verify this job was built per the change.'
    );
    expect(screen.getByTestId('kiosk-change-list')).toHaveTextContent('(rev A job)');
    fireEvent.click(screen.getByRole('button', { name: 'Verify CL-0051 on this unit' }));
    expect(onVerify).toHaveBeenCalledWith(OLD);
  });

  it('a recorded-only list carries no old-revision line', () => {
    render(<KioskChangeList changes={[RECORDED]} />);
    expect(screen.queryByTestId('kiosk-change-old-revision')).not.toBeInTheDocument();
  });

  it('the queue, crew and held cards carry the old-revision chip and name', () => {
    const { unmount } = render(<KioskQueueCard item={{ ...ROW, engineering_changes: [OLD] }} onSelect={jest.fn()} />);
    expect(screen.getByTestId('kiosk-changed-chip')).toHaveTextContent('(rev A job)');
    expect(screen.getByRole('button', { name: /changed, verify \(rev A job\)/i })).toBeInTheDocument();
    unmount();

    const crewRow = { ...ROW, roster: [], engineering_changes: [OLD] } as unknown as KioskCrewQueueItem;
    const crew = render(<KioskCrewJobCard item={crewRow} nowMs={Date.now()} onSelect={jest.fn()} />);
    expect(screen.getByRole('button', { name: /changed, verify \(rev A job\)/i })).toBeInTheDocument();
    crew.unmount();

    render(
      <KioskHeldCard
        item={{ ...ROW, status: 'on_hold', startable: false, hold: null, engineering_changes: [OLD] }}
        onResume={jest.fn()}
      />
    );
    expect(screen.getByTestId('kiosk-changed-chip')).toHaveTextContent('Changed — verify (rev A job)');
  });
});
