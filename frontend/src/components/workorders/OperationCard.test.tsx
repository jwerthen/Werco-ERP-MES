/**
 * OperationCard in isolation — the laser-nest presentation the page-level suites
 * cannot reach.
 *
 * On the work order detail page the Laser Nest Package card is shown whenever any
 * operation carries a nest, so the page always renders the chip as the
 * `#nest-<id>` cross-link. The card's other branch (no panel on the page: the same
 * identifier, presented compactly, not a link) and the spec line's skipping of
 * missing descriptors inside the rendered card are pinned here.
 */

import React from 'react';
import { render, screen, within } from '@testing-library/react';
import type { LaserNestInfo, WorkOrderOperation } from '../../types';
import OperationCard, { type OperationCardProps } from './OperationCard';

const NEST: LaserNestInfo = {
  id: 501,
  nest_name: 'nest-p003',
  cnc_number: '06247',
  cnc_file_name: 'nest-p003.pdf',
  planned_runs: 12,
  completed_runs: 4,
  remaining_runs: 8,
  material: 'A36',
  thickness: '0.250',
  sheet_size: '60×144',
  has_document: true,
};

const NEST_DESCRIPTION = 'CNC: nest-p003.pdf | Planned runs: 12 | Material: A36 | Thickness: 0.250 | Sheet: 60×144';

const nestOperation = (nest: Partial<LaserNestInfo> = {}): WorkOrderOperation =>
  ({
    id: 81,
    work_order_id: 42,
    sequence: 10,
    operation_number: 'Nest 1',
    operation_group: 'LASER',
    name: 'Laser Cut - 06247',
    description: NEST_DESCRIPTION,
    status: 'in_progress',
    quantity_complete: 4,
    laser_nest: { ...NEST, ...nest },
  }) as WorkOrderOperation;

function renderCard(props: Partial<OperationCardProps> & { operation: WorkOrderOperation }) {
  return render(
    <ul aria-label="Operations">
      <OperationCard
        label="Nest 1"
        target={12}
        nestPanelShown={false}
        statusPill={<span>in progress</span>}
        inspection={null}
        notices={null}
        unaccountedChip={null}
        estHours="1.75"
        adminMeta={null}
        actions={<button type="button">Steps</button>}
        stepsPanel={null}
        {...props}
      />
    </ul>
  );
}

const card = () => screen.getByRole('listitem', { name: 'Laser Cut - 06247' });

describe('OperationCard — laser nest without the Laser Nest Package panel', () => {
  it('shows the CNC# chip compactly, not as a link, with no file name or runs', () => {
    renderCard({ operation: nestOperation() });
    expect(within(card()).queryByRole('link')).not.toBeInTheDocument();
    expect(within(card()).getByText('CNC# 06247')).toHaveClass('font-mono');
    expect(within(card()).getByTitle('Reference PDF attached')).toBeInTheDocument();
    expect(within(card()).getByTestId('laser-nest-spec').textContent).toBe('A36 · 0.250 · 60×144');
    // No "File:" / "Runs:" lines, no description repeating the file and planned runs.
    expect(card()).not.toHaveTextContent('File:');
    expect(card()).not.toHaveTextContent('Runs:');
    expect(card()).not.toHaveTextContent('nest-p003.pdf');
    expect(card()).not.toHaveTextContent('Planned runs');
    expect(card()).not.toHaveTextContent(NEST_DESCRIPTION);
    // The progress row carries the runs, once.
    expect(card()).toHaveTextContent('4/12 runs');
  });

  it('links the chip to the nest panel when it is on the page', () => {
    renderCard({ operation: nestOperation(), nestPanelShown: true });
    const chip = within(card()).getByRole('link');
    expect(chip).toHaveAttribute('href', '#nest-501');
    expect(chip).toHaveTextContent('CNC# 06247');
    expect(chip).not.toHaveTextContent('4/12');
  });

  it('falls back to the nest name without a CNC#, and drops the paperclip without a document', () => {
    renderCard({ operation: nestOperation({ cnc_number: null, has_document: false }) });
    expect(within(card()).getByText('nest-p003')).toBeInTheDocument();
    expect(card()).not.toHaveTextContent('CNC#');
    expect(within(card()).queryByTitle('Reference PDF attached')).not.toBeInTheDocument();
  });

  it.each([
    [{ material: null }, '0.250 · 60×144'],
    [{ thickness: null }, 'A36 · 60×144'],
    [{ sheet_size: null }, 'A36 · 0.250'],
    [{ material: null, sheet_size: '' }, '0.250'],
  ] as Array<[Partial<LaserNestInfo>, string]>)(
    'skips missing descriptors (%p) without a stray separator',
    (missing, expected) => {
      renderCard({ operation: nestOperation(missing) });
      expect(within(card()).getByTestId('laser-nest-spec').textContent).toBe(expected);
      expect(card().textContent).not.toMatch(/(^|\s)·\s*·|·\s*$|^\s*·/);
    }
  );

  it('renders no spec line at all when every descriptor is missing', () => {
    renderCard({ operation: nestOperation({ material: null, thickness: null, sheet_size: null }) });
    expect(card()).not.toHaveTextContent('·');
    expect(within(card()).getByText('CNC# 06247')).toBeInTheDocument();
  });
});

describe('OperationCard — non-nest operation', () => {
  it('shows the description clamped, and no nest chip', () => {
    const description = 'Deburr all edges and break every sharp corner before bending';
    renderCard({
      operation: {
        id: 82,
        work_order_id: 42,
        sequence: 20,
        operation_number: '20',
        name: 'Laser Cut - 06247',
        description,
        status: 'in_progress',
        quantity_complete: 4,
      } as WorkOrderOperation,
      target: 12,
    });
    expect(within(card()).getByText(description)).toHaveClass('line-clamp-2');
    expect(card()).not.toHaveTextContent('CNC#');
    expect(card()).toHaveTextContent('4/12');
    expect(card()).not.toHaveTextContent('4/12 runs');
  });
});
