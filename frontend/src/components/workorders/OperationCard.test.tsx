/**
 * OperationCard in isolation — the laser-nest presentation the page-level suites
 * cannot reach.
 *
 * The nest chip is the nest's PDF button when a PDF is attached (it hands the nest
 * id to the page's viewer). Without one, on the work order detail page, it is the
 * `#nest-<id>` cross-link, since the Laser Nest Package card is shown whenever any
 * operation carries a nest. The card's other branch (no panel on the page: the
 * same identifier as plain text) and the spec line's skipping of missing
 * descriptors inside the rendered card are pinned here.
 */

import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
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
        onViewNestPdf={jest.fn()}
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
  it('shows the CNC# chip as the PDF button, with no file name or runs', () => {
    const onViewNestPdf = jest.fn();
    renderCard({ operation: nestOperation(), onViewNestPdf });
    expect(within(card()).queryByRole('link')).not.toBeInTheDocument();
    const chip = within(card()).getByRole('button', { name: 'View PDF for CNC# 06247' });
    expect(chip).toHaveAttribute('aria-haspopup', 'dialog');
    expect(within(chip).getByText('CNC# 06247')).toHaveClass('font-mono');
    fireEvent.click(chip);
    expect(onViewNestPdf).toHaveBeenCalledWith(501);
    expect(within(card()).getByTestId('laser-nest-spec').textContent).toBe('A36 · 0.250 · 60×144');
    // No "File:" / "Runs:" lines, no description repeating the file and planned runs.
    expect(card()).not.toHaveTextContent('File:');
    expect(card()).not.toHaveTextContent('Runs:');
    expect(card().innerHTML).not.toContain('nest-p003.pdf');
    expect(card()).not.toHaveTextContent('Planned runs');
    expect(card()).not.toHaveTextContent(NEST_DESCRIPTION);
    // The progress row carries the runs, once.
    expect(card()).toHaveTextContent('4/12 runs');
  });

  it('keeps the PDF button when the nest panel is on the page', () => {
    const onViewNestPdf = jest.fn();
    renderCard({ operation: nestOperation(), nestPanelShown: true, onViewNestPdf });
    expect(within(card()).queryByRole('link')).not.toBeInTheDocument();
    fireEvent.click(within(card()).getByRole('button', { name: 'View PDF for CNC# 06247' }));
    expect(onViewNestPdf).toHaveBeenCalledWith(501);
  });

  it('links a chip without a PDF to the nest panel when it is on the page', () => {
    renderCard({ operation: nestOperation({ has_document: false }), nestPanelShown: true });
    const chip = within(card()).getByRole('link');
    expect(chip).toHaveAttribute('href', '#nest-501');
    expect(chip).toHaveTextContent('CNC# 06247');
    expect(chip).not.toHaveTextContent('4/12');
    expect(within(card()).queryByRole('button', { name: /View PDF/ })).not.toBeInTheDocument();
  });

  it('shows a chip without a PDF as plain text, falling back to the nest name without a CNC#', () => {
    renderCard({ operation: nestOperation({ cnc_number: null, has_document: false }) });
    expect(within(card()).getByText('nest-p003')).toBeInTheDocument();
    expect(card()).not.toHaveTextContent('CNC#');
    expect(within(card()).queryByRole('link')).not.toBeInTheDocument();
    expect(within(card()).queryByRole('button', { name: /View PDF/ })).not.toBeInTheDocument();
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
