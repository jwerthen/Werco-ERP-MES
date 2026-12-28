import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { CommercialPanel } from './CommercialPanel';
import { fabricationQuoteApi } from './api';
import { emptyPlan, newEvidence } from './types';
import type { CommercialTerms, DueDatePromiseResult, QuotePlan } from './types';

jest.mock('./api', () => ({
  fabricationQuoteApi: {
    commercial: jest.fn(),
    saveCommercial: jest.fn(),
    computeDueDatePromise: jest.fn(),
    computeQuantityTiers: jest.fn(),
  },
}));

const mocked = fabricationQuoteApi as jest.Mocked<typeof fabricationQuoteApi>;

const samplePlan = (): QuotePlan => ({
  ...emptyPlan(),
  parts: [
    {
      id: 'p1',
      name: 'Panel',
      make_or_buy: 'make',
      costing_complete: true,
      purchase_unit_cost: null,
      evidence: newEvidence(),
    },
  ],
  roots: [{ part_id: 'p1', quantity: '10' }],
});

const defaultTerms = (): CommercialTerms => ({
  quote_id: 42,
  persisted: false,
  version: 0,
  rfq_type: 'firm',
  win_probability: 0.35,
  disposition: 'open',
  loss_reason: null,
  competitor_name: null,
  price_delta_pct: null,
  disposition_note: '',
  disposition_at: null,
  payment_terms: 'Net 30',
  valid_days: 30,
  quantity_tiers: [],
  lead_time_tiers: [],
  promised_lead_time_days: null,
  promised_due_date: null,
  due_date_snapshot: null,
  updated_at: null,
});

const samplePromise = (): DueDatePromiseResult => ({
  quote_id: 42,
  as_of: '2026-12-28',
  include_contingent_rfq: true,
  buffer_factor: 1.15,
  contingent_open_rfq_count: 3,
  allowances: { engineering_days: 1, material_procurement_days: 2, outside_service_days: 0 },
  comparison: {
    naive_fixed_days: 14,
    committed_only_days: 13,
    load_and_contingent_days: 17,
    contingent_rfq_delta_days: 4,
    at_risk_if_fixed_promise: true,
  },
  recommended_standard_days: 17,
  recommended_due_date: '2027-01-20',
  lead_time_tiers: [
    {
      tier_code: 'standard',
      label: 'Standard (Load-Aware)',
      business_days: 17,
      promised_date: '2027-01-20',
      rush_surcharge_pct: '0',
      selling_price: '1000.000000',
      currency: 'USD',
      capacity_status: 'congested',
    },
    {
      tier_code: 'expedite',
      label: 'Expedite (Priority Queue / +15%)',
      business_days: 12,
      promised_date: '2027-01-13',
      rush_surcharge_pct: '15',
      selling_price: '1150.000000',
      currency: 'USD',
      capacity_status: 'overtime_recommended',
    },
  ],
  bottlenecks: [
    {
      process_family: 'laser',
      committed_backlog_hours: 80,
      contingent_rfq_hours: 32,
      this_quote_hours: 6,
      effective_daily_capacity_hours: 10,
      capacity_source: 'work_centers',
      projected_queue_days: 11.8,
      utilization_status: 'congested',
    },
  ],
  warnings: ['A flat 14-day promise is at risk: projected load requires 17 business days.'],
});

beforeEach(() => {
  jest.clearAllMocks();
  mocked.commercial.mockResolvedValue(defaultTerms());
});

test('calculates load-aware due date, applies tier, computes quantity tiers, and saves commercial terms', async () => {
  mocked.computeDueDatePromise.mockResolvedValue(samplePromise());
  mocked.computeQuantityTiers.mockResolvedValue({
    quote_id: 42,
    currency: 'USD',
    quantity_tiers: [
      {
        quantity: '1',
        total_cost: '300',
        selling_price: '400',
        unit_price: '400',
        can_approve: true,
        blocking_issue_count: 0,
        currency: 'USD',
      },
      {
        quantity: '10',
        total_cost: '750',
        selling_price: '1000',
        unit_price: '100',
        can_approve: true,
        blocking_issue_count: 0,
        currency: 'USD',
      },
    ],
  });
  mocked.saveCommercial.mockResolvedValue({
    ...defaultTerms(),
    persisted: true,
    version: 1,
    disposition: 'lost',
    loss_reason: 'price',
    promised_lead_time_days: 17,
    promised_due_date: '2027-01-20',
  });

  render(<CommercialPanel quoteId={42} plan={samplePlan()} canWrite={true} busy={false} />);

  await screen.findByLabelText('RFQ type');

  // 1. Compute due-date promise & apply standard tier
  fireEvent.click(screen.getByRole('button', { name: /Calculate load-aware due date/i }));
  expect(await screen.findByRole('alert')).toHaveTextContent(/Flat 14-day promise is at risk/i);
  expect(screen.getByText('laser')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /Apply standard tier/i }));

  // 2. Compute quantity tiers
  fireEvent.click(screen.getByRole('button', { name: /Compute quantity tiers/i }));
  expect(await screen.findByText(/Quantity-break schedule/i)).toBeInTheDocument();

  // 3. Record lost disposition with loss reason & save
  fireEvent.change(screen.getByLabelText('Commercial disposition'), { target: { value: 'lost' } });
  fireEvent.change(screen.getByLabelText('Loss reason'), { target: { value: 'price' } });
  fireEvent.click(screen.getByRole('button', { name: /Save commercial terms/i }));

  await waitFor(() =>
    expect(mocked.saveCommercial).toHaveBeenCalledWith(
      42,
      expect.objectContaining({
        disposition: 'lost',
        loss_reason: 'price',
        promised_lead_time_days: 17,
        promised_due_date: '2027-01-20',
        quantity_tiers: expect.arrayContaining([expect.objectContaining({ quantity: '10' })]),
        lead_time_tiers: expect.arrayContaining([expect.objectContaining({ tier_code: 'standard' })]),
      })
    )
  );
  expect(await screen.findByText(/Saved commercial terms \(v1\)/)).toBeInTheDocument();
});
