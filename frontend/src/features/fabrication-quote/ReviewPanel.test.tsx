import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { ReviewPanel } from './ReviewPanel';
import type { CalculationResult, QuotePlan } from './types';

const basePlan: QuotePlan = {
  schema_version: '1',
  currency: 'USD',
  parts: [
    {
      id: 'p1',
      name: 'AIDVFDC060-SPC-SKID',
      make_or_buy: 'make',
      costing_complete: false,
      purchase_unit_cost: null,
      evidence: { reviewed: false, source: 'AID-SKID.pdf', status: 'assumption', note: null },
    },
  ],
  roots: [{ part_id: 'p1', quantity: '1' }],
  bom: [],
  materials: [],
  operations: [],
  hardware: [],
  assumptions: [
    { id: 'a1', description: 'Material A36 steel', reviewed: false, source: 'AID-SKID.pdf p.1' },
    { id: 'a2', description: 'Powder Coat ANSI 61', reviewed: false, source: 'AID-SKID.pdf p.1' },
  ],
  source_reviews: [],
  target_margin: '0.30',
};

const blockedResult: CalculationResult = {
  engine_version: 'fabrication-1.0.0',
  input_hash: 'hash1',
  can_approve: false,
  issues: [
    { severity: 'blocking', code: 'assumption_review_required', path: 'assumptions.0', message: 'Every assumption requires review and a recorded basis.' },
    { severity: 'blocking', code: 'assumption_review_required', path: 'assumptions.1', message: 'Every assumption requires review and a recorded basis.' },
    { severity: 'blocking', code: 'review_required', path: 'parts.0.evidence', message: 'Estimator review is required.' },
    { severity: 'blocking', code: 'missing_recipe_input', path: 'operations.0.recipe.weld_length_mm', message: 'Required recipe input weld_length_mm is unknown.' },
  ],
  totals: { total_cost: null, selling_price: null, known_cost: '0' },
};

it('offers one-click AI Complete & Price All, Accept All Reviews Only, and Accept all assumptions', () => {
  const onChange = jest.fn();
  const onAiComplete = jest.fn().mockResolvedValue(undefined);

  render(
    <ReviewPanel
      plan={basePlan}
      onChange={onChange}
      result={blockedResult}
      current={true}
      editable={true}
      quoteId={42}
      onAiComplete={onAiComplete}
    />
  );

  expect(screen.getByText(/resolve 4 blockers in one click/i)).toBeInTheDocument();
  expect(screen.getByText(/1 missing cost\/recipe input and 3 review flags/i)).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: /AI Complete & Price All/i }));
  expect(onAiComplete).toHaveBeenCalledWith({ fill_missing_inputs: true, accept_reviewed: true });

  fireEvent.click(screen.getByRole('button', { name: /Accept All Reviews Only \(3\)/i }));
  expect(onAiComplete).toHaveBeenCalledWith({ fill_missing_inputs: false, accept_reviewed: true });

  fireEvent.click(screen.getByRole('button', { name: /Accept all assumptions \(2\)/i }));
  expect(onChange).toHaveBeenCalledWith(
    expect.objectContaining({
      assumptions: expect.arrayContaining([
        expect.objectContaining({ id: 'a1', reviewed: true }),
        expect.objectContaining({ id: 'a2', reviewed: true }),
      ]),
    })
  );
});
