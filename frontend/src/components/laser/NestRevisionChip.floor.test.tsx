/**
 * The "Rev B" chip — shown beside a nest's CNC number ONLY once the nest has been
 * replaced. An unrevised nest ("A", or a payload from a server that predates the
 * field) renders exactly as before on every floor screen.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import NestRevisionChip from './NestRevisionChip';
import LaserNestOperatorPanel from './LaserNestOperatorPanel';
import KioskQueueCard from '../kiosk/KioskQueueCard';
import { KioskQueueItem } from '../kiosk/kioskConstants';
import LaserNestSummary from '../workorders/LaserNestSummary';
import type { LaserNestInfo } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: { fetchLaserNestDocument: jest.fn() },
}));

const nest = (revision?: string): LaserNestInfo => ({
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
  has_document: false,
  ...(revision !== undefined ? { revision } : {}),
});

const queueItem = (revision?: string): KioskQueueItem => ({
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
  laser_nest: nest(revision),
});

describe('NestRevisionChip', () => {
  it.each([undefined, null, '', 'A', ' A '])('renders nothing for an unrevised nest (%p)', revision => {
    const { container } = render(<NestRevisionChip revision={revision} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders "Rev B" as text without a handler, and as a history button with one', async () => {
    const user = userEvent.setup();
    const { rerender } = render(<NestRevisionChip revision="B" />);
    expect(screen.getByTestId('nest-revision-chip')).toHaveTextContent('Rev B');
    expect(screen.queryByRole('button')).not.toBeInTheDocument();

    const onClick = jest.fn();
    rerender(<NestRevisionChip revision="B" nestLabel="CNC# 4455" onClick={onClick} />);
    await user.click(screen.getByRole('button', { name: 'Rev B of CNC# 4455: view change history' }));
    expect(onClick).toHaveBeenCalledTimes(1);
  });
});

describe('kiosk queue card', () => {
  it('shows the chip for a replaced nest', () => {
    render(<KioskQueueCard onSelect={jest.fn()} item={queueItem('B')} />);
    expect(screen.getByText(/CNC# 4455/)).toBeInTheDocument();
    expect(screen.getByTestId('nest-revision-chip')).toHaveTextContent('Rev B');
  });

  it.each([undefined, 'A'])('shows no chip for an unrevised nest (%p)', revision => {
    render(<KioskQueueCard onSelect={jest.fn()} item={queueItem(revision)} />);
    expect(screen.getByText(/CNC# 4455/)).toBeInTheDocument();
    expect(screen.queryByTestId('nest-revision-chip')).not.toBeInTheDocument();
    expect(screen.queryByText(/Rev /)).not.toBeInTheDocument();
  });
});

describe('crew station nest panel (LaserNestOperatorPanel)', () => {
  it('shows the chip only for a replaced nest', () => {
    const { rerender } = render(<LaserNestOperatorPanel nest={nest('C')} size="kiosk" allowPreview={false} />);
    expect(screen.getByTestId('nest-revision-chip')).toHaveTextContent('Rev C');

    rerender(<LaserNestOperatorPanel nest={nest('A')} size="kiosk" allowPreview={false} />);
    expect(screen.queryByTestId('nest-revision-chip')).not.toBeInTheDocument();
  });
});

describe('work order operation row (LaserNestSummary)', () => {
  it('makes the chip open the history for a replaced nest, and adds nothing for an unrevised one', async () => {
    const user = userEvent.setup();
    const onViewHistory = jest.fn();
    const { rerender } = render(
      <LaserNestSummary nest={nest('B')} linkToPanel={false} onViewPdf={jest.fn()} onViewHistory={onViewHistory} />
    );
    await user.click(screen.getByRole('button', { name: /rev b of cnc# 4455/i }));
    expect(onViewHistory).toHaveBeenCalledWith(7);

    rerender(
      <LaserNestSummary nest={nest('A')} linkToPanel={false} onViewPdf={jest.fn()} onViewHistory={onViewHistory} />
    );
    expect(screen.queryByRole('button', { name: /rev/i })).not.toBeInTheDocument();
  });
});
