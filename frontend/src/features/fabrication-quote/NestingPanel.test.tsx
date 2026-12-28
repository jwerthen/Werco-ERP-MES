import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { NestingPanel } from './NestingPanel';
import { fabricationQuoteApi } from './api';
import { emptyPlan, newEvidence } from './types';
import type { QuoteFile, QuotePlan } from './types';

jest.mock('./api', () => ({
  fabricationQuoteApi: {
    nest: jest.fn(),
    nestCandidates: jest.fn(),
  },
}));

const mocked = fabricationQuoteApi as jest.Mocked<typeof fabricationQuoteApi>;

const samplePlan = (): QuotePlan => ({
  ...emptyPlan(),
  parts: [
    {
      id: 'part-l',
      name: 'L Bracket',
      make_or_buy: 'make',
      costing_complete: false,
      purchase_unit_cost: null,
      evidence: newEvidence(),
    },
  ],
  roots: [{ part_id: 'part-l', quantity: '2' }],
});

const sampleFiles = (): QuoteFile[] => [
  {
    id: 10,
    file_name: 'l_bracket.dxf',
    sha256: 'a'.repeat(64),
    analysis: { kind: 'dxf' },
  },
];

beforeEach(() => {
  jest.clearAllMocks();
});

test('loads DXF/STEP contours, auto-selects T1 tier, and renders T1 part-in-hole & remnant result', async () => {
  mocked.nestCandidates.mockResolvedValue({
    recommended_solver_tier: 'T1',
    skipped: [],
    candidates: [
      {
        candidate_id: 'dxf-10-1',
        kind: 'dxf',
        source_file_id: 10,
        source_file_name: 'l_bracket.dxf',
        part_id: 'part-l',
        part_name: 'l_bracket',
        quantity: 2,
        thickness_mm: 3,
        width_mm: 80,
        height_mm: 80,
        outline: [
          [0, 0],
          [80, 0],
          [80, 20],
          [20, 20],
          [20, 80],
          [0, 80],
        ],
        holes: [],
        net_area_mm2: 2800,
        bounding_area_mm2: 6400,
        fill_ratio: 0.438,
        is_concave: true,
        has_holes: false,
        recommended_solver_tier: 'T1',
      },
    ],
  });

  mocked.nest.mockResolvedValue({
    status: 'complete',
    solver: 'true-shape-counted-work-v1',
    solver_tier: 'T1',
    sheet_count: 1,
    fully_priced: true,
    cost_by_currency: { USD: '100.00' },
    remnant_credit_by_currency: { USD: '22.500000' },
    net_cost_by_currency: { USD: '77.500000' },
    validation_report: {
      passed: true,
      checks_performed: 5,
      part_in_hole_count: 1,
      true_area_utilization_pct: 46.2,
    },
    sheets_used: [
      {
        stock_id: 'stock-1',
        stock_instance: 1,
        part_count: 2,
        remnant_drop_mm: {
          bounds_mm: [120, 0, 1000, 1000],
          width_mm: 880,
          height_mm: 1000,
          area_mm2: 880000,
          usable: true,
          credit: '22.500000',
          currency: 'USD',
        },
      },
    ],
    placements: [
      {
        part_id: 'part-l',
        part_instance: 1,
        stock_id: 'stock-1',
        stock_instance: 1,
        envelope_mm: [2, 2, 82, 82],
        outline_mm: [
          [2, 2],
          [82, 2],
          [82, 22],
          [22, 22],
          [22, 82],
          [2, 82],
        ],
        holes_mm: [],
        nested_in_hole: false,
      },
    ],
  });

  render(
    <NestingPanel
      quoteId={42}
      plan={samplePlan()}
      files={sampleFiles()}
      onChange={jest.fn()}
      onSave={jest.fn().mockResolvedValue(undefined)}
      canSave={true}
      editable={true}
      busy={false}
    />
  );

  fireEvent.click(screen.getByRole('button', { name: /Load contours from DXF\/STEP/i }));
  expect(await screen.findByText(/Loaded 1 true-shape contour candidate/i)).toBeInTheDocument();
  expect(screen.getByLabelText('Nesting solver tier')).toHaveValue('T1');

  // Fill material, stock, spacing & margin, and enable remnant policy
  fireEvent.change(screen.getByLabelText('Exact material identity'), { target: { value: 'A36' } });
  fireEvent.click(screen.getByRole('button', { name: /Add stock/i }));
  fireEvent.change(screen.getByLabelText('Stock material identity'), { target: { value: 'A36' } });
  fireEvent.change(screen.getByLabelText(/Purchased price \/ sheet/i), { target: { value: '100' } });
  fireEvent.change(screen.getByLabelText('Stock thickness (mm)'), { target: { value: '3' } });
  fireEvent.change(screen.getByLabelText('Stock width (mm)'), { target: { value: '1000' } });
  fireEvent.change(screen.getByLabelText('Stock height (mm)'), { target: { value: '1000' } });
  fireEvent.change(screen.getByLabelText('Part spacing (mm)'), { target: { value: '2' } });
  fireEvent.change(screen.getByLabelText('Sheet edge margin (mm)'), { target: { value: '2' } });
  fireEvent.click(screen.getByLabelText(/Estimate guillotine remnant drop credit/i));

  fireEvent.click(screen.getByRole('button', { name: /Calculate nest/i }));

  await waitFor(() =>
    expect(mocked.nest).toHaveBeenCalledWith(
      expect.objectContaining({
        solver_tier: 'T1',
        allow_part_in_hole: true,
        remnant_policy: expect.objectContaining({ enabled: true, credit_rate: 0.5 }),
        parts: [expect.objectContaining({ id: 'part-l', outline: expect.any(Array) })],
      })
    )
  );

  expect(await screen.findByText(/True-area yield: 46.2%/)).toBeInTheDocument();
  expect(screen.getByText(/1 part-in-hole/)).toBeInTheDocument();
  expect(screen.getByText(/Independent validator passed \(5 checks\)/)).toBeInTheDocument();
  expect(screen.getByText(/Whole-sheet stock cash:/)).toBeInTheDocument();
  expect(screen.getByText(/Est. remnant credit:/)).toBeInTheDocument();
});
