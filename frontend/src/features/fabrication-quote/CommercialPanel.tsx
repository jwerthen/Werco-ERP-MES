import React, { useEffect, useState } from 'react';
import { CalendarClock, CheckCircle2, Layers, Save, TrendingUp } from 'lucide-react';
import { fabricationQuoteApi } from './api';
import { Card, Empty, Field, Section, SelectField, TextField, Toggle } from './components';
import { money, readableError } from './model';
import type {
  CommercialDisposition,
  CommercialTerms,
  DueDatePromiseResult,
  LeadTimeTier,
  LossReason,
  QuantityTier,
  QuotePlan,
  RfqType,
} from './types';

interface Props {
  quoteId: number;
  plan: QuotePlan;
  canWrite: boolean;
  busy: boolean;
}

const rfqTypeOptions: { value: RfqType; label: string }[] = [
  { value: 'firm', label: 'Firm RFQ' },
  { value: 'budgetary', label: 'Budgetary / ROM' },
  { value: 'repeat', label: 'Repeat order' },
  { value: 'expedite', label: 'Expedite / Rush' },
  { value: 'engineering_change', label: 'Engineering change (ECO)' },
];

const dispositionOptions: { value: CommercialDisposition; label: string }[] = [
  { value: 'open', label: 'Open (in pipeline)' },
  { value: 'won', label: 'Won' },
  { value: 'lost', label: 'Lost' },
  { value: 'no_bid', label: 'No-bid' },
  { value: 'expired', label: 'Expired' },
];

const lossReasonOptions: { value: string; label: string }[] = [
  { value: '', label: 'Select loss reason' },
  { value: 'price', label: 'Price / margin' },
  { value: 'lead_time', label: 'Lead time / delivery' },
  { value: 'capability', label: 'Capability / process' },
  { value: 'quality_cert', label: 'Quality / Nadcap / cert' },
  { value: 'customer_cancelled', label: 'Customer cancelled project' },
  { value: 'no_response', label: 'No customer response' },
  { value: 'other', label: 'Other' },
];

export function CommercialPanel({ quoteId, plan, canWrite, busy }: Props) {
  const [terms, setTerms] = useState<CommercialTerms | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  // Editable commercial state
  const [rfqType, setRfqType] = useState<RfqType>('firm');
  const [winProbPct, setWinProbPct] = useState('35');
  const [disposition, setDisposition] = useState<CommercialDisposition>('open');
  const [lossReason, setLossReason] = useState<string>('');
  const [competitorName, setCompetitorName] = useState('');
  const [priceDeltaPct, setPriceDeltaPct] = useState('');
  const [dispositionNote, setDispositionNote] = useState('');
  const [paymentTerms, setPaymentTerms] = useState('Net 30');
  const [validDays, setValidDays] = useState('30');
  const [quantityTiers, setQuantityTiers] = useState<QuantityTier[]>([]);
  const [leadTimeTiers, setLeadTimeTiers] = useState<LeadTimeTier[]>([]);
  const [promisedDays, setPromisedDays] = useState<number | null>(null);
  const [promisedDate, setPromisedDate] = useState<string | null>(null);
  const [dueDateSnapshot, setDueDateSnapshot] = useState<Record<string, unknown> | null>(null);

  // Due-date promising inputs
  const [engDays, setEngDays] = useState('1');
  const [matDays, setMatDays] = useState('2');
  const [outDays, setOutDays] = useState('0');
  const [includeContingent, setIncludeContingent] = useState(true);
  const [promiseResult, setPromiseResult] = useState<DueDatePromiseResult | null>(null);
  const [promising, setPromising] = useState(false);

  // Quantity-tier computation input
  const [qtyInput, setQtyInput] = useState('1, 10, 25, 100');
  const [computingQty, setComputingQty] = useState(false);

  const hydrate = (data: CommercialTerms) => {
    setTerms(data);
    setRfqType(data.rfq_type);
    setWinProbPct(String(Math.round(data.win_probability * 100)));
    setDisposition(data.disposition);
    setLossReason(data.loss_reason || '');
    setCompetitorName(data.competitor_name || '');
    setPriceDeltaPct(data.price_delta_pct == null ? '' : String(data.price_delta_pct));
    setDispositionNote(data.disposition_note || '');
    setPaymentTerms(data.payment_terms || 'Net 30');
    setValidDays(String(data.valid_days || 30));
    setQuantityTiers(data.quantity_tiers || []);
    setLeadTimeTiers(data.lead_time_tiers || []);
    setPromisedDays(data.promised_lead_time_days);
    setPromisedDate(data.promised_due_date);
    setDueDateSnapshot(data.due_date_snapshot);
  };

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    void fabricationQuoteApi
      .commercial(quoteId)
      .then(data => {
        if (active) hydrate(data);
      })
      .catch(e => {
        if (active) setError(readableError(e));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [quoteId]);

  const computePromise = async () => {
    if (promising) return;
    setPromising(true);
    setError('');
    setNotice('');
    try {
      const res = await fabricationQuoteApi.computeDueDatePromise(quoteId, {
        engineering_days: Number(engDays) || 0,
        material_procurement_days: Number(matDays) || 0,
        outside_service_days: Number(outDays) || 0,
        include_contingent_rfq: includeContingent,
      });
      setPromiseResult(res);
    } catch (e) {
      setError(readableError(e));
    } finally {
      setPromising(false);
    }
  };

  const applyPromiseTier = (tier: LeadTimeTier) => {
    if (!promiseResult) return;
    setLeadTimeTiers(promiseResult.lead_time_tiers);
    setPromisedDays(tier.business_days);
    setPromisedDate(tier.promised_date);
    setDueDateSnapshot(promiseResult as unknown as Record<string, unknown>);
    setNotice(`Selected ${tier.label} (${tier.business_days} business days · due ${tier.promised_date}). Save commercial terms to persist.`);
  };

  const computeTiers = async () => {
    if (computingQty) return;
    setError('');
    setNotice('');
    const quantities = qtyInput
      .split(',')
      .map(v => v.trim())
      .filter(Boolean);
    if (!quantities.length || quantities.length > 6) {
      setError('Enter one to six positive quantities separated by commas.');
      return;
    }
    setComputingQty(true);
    try {
      const res = await fabricationQuoteApi.computeQuantityTiers(quoteId, quantities);
      setQuantityTiers(res.quantity_tiers);
      setNotice(`Computed ${res.quantity_tiers.length} quantity break tier(s). Save commercial terms to persist.`);
    } catch (e) {
      setError(readableError(e));
    } finally {
      setComputingQty(false);
    }
  };

  const save = async () => {
    if (!canWrite || saving || busy) return;
    setError('');
    setNotice('');
    if (disposition === 'lost' && !lossReason) {
      setError('Select a loss reason when recording a lost quote.');
      return;
    }
    const prob = Number(winProbPct);
    if (!Number.isFinite(prob) || prob < 0 || prob > 100) {
      setError('Win probability must be between 0% and 100%.');
      return;
    }
    const valid = Number(validDays);
    if (!Number.isInteger(valid) || valid < 1 || valid > 365) {
      setError('Quote validity must be 1..365 days.');
      return;
    }
    setSaving(true);
    try {
      const updated = await fabricationQuoteApi.saveCommercial(quoteId, {
        ...(terms && terms.persisted ? { expected_version: terms.version } : {}),
        rfq_type: rfqType,
        win_probability: Number((prob / 100).toFixed(4)),
        disposition,
        loss_reason: disposition === 'lost' ? (lossReason as LossReason) : null,
        competitor_name: competitorName.trim() || null,
        price_delta_pct: priceDeltaPct.trim() === '' ? null : Number(priceDeltaPct),
        disposition_note: dispositionNote,
        payment_terms: paymentTerms.trim() || 'Net 30',
        valid_days: valid,
        quantity_tiers: quantityTiers,
        lead_time_tiers: leadTimeTiers,
        promised_lead_time_days: promisedDays,
        promised_due_date: promisedDate,
        due_date_snapshot: dueDateSnapshot,
      });
      hydrate(updated);
      setNotice(`Saved commercial terms (v${updated.version}).`);
    } catch (e) {
      setError(readableError(e));
    } finally {
      setSaving(false);
    }
  };

  if (loading && !terms) {
    return (
      <Section title="Commercial terms & due-date promising" description="Loading commercial record…">
        <Empty>Loading commercial terms…</Empty>
      </Section>
    );
  }

  return (
    <>
      {error && (
        <div className="fq-alert" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="fq-notice" role="status">
          <CheckCircle2 size={16} />
          {notice}
        </div>
      )}

      <Section
        title="Commercial terms & win/loss disposition"
        description="Persisted separately from frozen cost revisions so sales disposition, win probability, and customer tiers stay auditable after approval."
        action={
          <button
            type="button"
            className="fq-btn fq-btn-primary"
            disabled={!canWrite || saving || busy}
            onClick={() => void save()}
          >
            <Save size={15} />
            {saving ? 'Saving…' : 'Save commercial terms'}
          </button>
        }
      >
        <fieldset disabled={!canWrite || saving || busy}>
          <div className="fq-grid fq-grid-3">
            <SelectField
              label="RFQ type"
              value={rfqType}
              onChange={v => setRfqType(v as RfqType)}
              options={rfqTypeOptions}
            />
            <Field label="Win probability (%)" hint="Weights contingent shop load while open">
              <input
                type="number"
                min="0"
                max="100"
                step="5"
                value={winProbPct}
                onChange={e => setWinProbPct(e.target.value)}
              />
            </Field>
            <SelectField
              label="Commercial disposition"
              value={disposition}
              onChange={v => setDisposition(v as CommercialDisposition)}
              options={dispositionOptions}
            />
            <TextField label="Payment terms" value={paymentTerms} onChange={setPaymentTerms} placeholder="Net 30" />
            <Field label="Quote validity (days)">
              <input
                type="number"
                min="1"
                max="365"
                value={validDays}
                onChange={e => setValidDays(e.target.value)}
              />
            </Field>
            <Field label="Promised lead time">
              <input
                type="text"
                readOnly
                value={
                  promisedDays != null && promisedDate
                    ? `${promisedDays} business days · ${promisedDate}`
                    : 'Not promised yet'
                }
              />
            </Field>
          </div>

          {disposition === 'lost' && (
            <div className="fq-grid fq-grid-3">
              <SelectField
                label="Loss reason"
                value={lossReason}
                onChange={setLossReason}
                options={lossReasonOptions}
              />
              <TextField
                label="Winning competitor (optional)"
                value={competitorName}
                onChange={setCompetitorName}
                placeholder="e.g. Regional Fab Co."
              />
              <Field label="Price delta vs. winner (%)" hint="+12 means 12% above winning price">
                <input
                  type="number"
                  step="0.5"
                  value={priceDeltaPct}
                  onChange={e => setPriceDeltaPct(e.target.value)}
                  placeholder="e.g. 12.5"
                />
              </Field>
            </div>
          )}

          <TextField
            label="Commercial / disposition notes"
            value={dispositionNote}
            onChange={setDispositionNote}
            placeholder="Feedback from buyer, target price, delivery urgency…"
          />
        </fieldset>
      </Section>

      <Section
        title="Load-aware & contingent-RFQ due-date promising"
        description="Computes realistic Standard, Expedite, and Rush lead times from active work-center backlog plus win-probability-weighted open RFQs."
      >
        <div className="fq-grid fq-grid-3">
          <Field label="Engineering / programming (days)">
            <input type="number" min="0" max="60" value={engDays} onChange={e => setEngDays(e.target.value)} />
          </Field>
          <Field label="Material procurement (days)">
            <input type="number" min="0" max="180" value={matDays} onChange={e => setMatDays(e.target.value)} />
          </Field>
          <Field label="Outside service / finishing (days)">
            <input type="number" min="0" max="180" value={outDays} onChange={e => setOutDays(e.target.value)} />
          </Field>
        </div>
        <div className="fq-row">
          <Toggle
            label="Include contingent load from other open quotes"
            checked={includeContingent}
            onChange={setIncludeContingent}
          />
          <button
            type="button"
            className="fq-btn fq-btn-secondary"
            disabled={promising || busy}
            onClick={() => void computePromise()}
          >
            <CalendarClock size={15} />
            {promising ? 'Calculating load…' : 'Calculate load-aware due date'}
          </button>
        </div>

        {promiseResult && (
          <>
            {promiseResult.comparison.at_risk_if_fixed_promise && (
              <div className="fq-alert" role="alert">
                Flat {promiseResult.comparison.naive_fixed_days}-day promise is at risk: committed + contingent load
                requires {promiseResult.comparison.load_and_contingent_days} business days (+
                {promiseResult.comparison.contingent_rfq_delta_days} days from {promiseResult.contingent_open_rfq_count}{' '}
                open contingent RFQ(s)).
              </div>
            )}

            {promiseResult.warnings.length > 0 && (
              <ul className="fq-findings">
                {promiseResult.warnings.map((w, idx) => (
                  <li key={idx}>
                    <strong>Capacity note</strong>
                    <span>{w}</span>
                  </li>
                ))}
              </ul>
            )}

            <div className="fq-grid fq-grid-3">
              {promiseResult.lead_time_tiers.map(tier => (
                <Card key={tier.tier_code} title={tier.label}>
                  <p>
                    <strong>{tier.business_days} business days</strong> · Due {tier.promised_date}
                  </p>
                  <p className="fq-hint">
                    Surcharge: +{tier.rush_surcharge_pct}% · Price:{' '}
                    {tier.selling_price == null ? 'Unresolved' : money(tier.selling_price, tier.currency)}
                  </p>
                  <button
                    type="button"
                    className="fq-btn fq-btn-secondary"
                    disabled={!canWrite || saving || busy}
                    onClick={() => applyPromiseTier(tier)}
                  >
                    Apply {tier.tier_code} tier
                  </button>
                </Card>
              ))}
            </div>

            <div className="fq-table-wrap">
              <table>
                <caption>Work-center bottleneck breakdown</caption>
                <thead>
                  <tr>
                    <th>Process family</th>
                    <th>Committed backlog (h)</th>
                    <th>Contingent RFQ (h)</th>
                    <th>This quote (h)</th>
                    <th>Daily capacity (h)</th>
                    <th>Queue days</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {promiseResult.bottlenecks.map(b => (
                    <tr key={b.process_family}>
                      <td>{b.process_family}</td>
                      <td>{b.committed_backlog_hours}</td>
                      <td>{b.contingent_rfq_hours}</td>
                      <td>{b.this_quote_hours}</td>
                      <td>
                        {b.effective_daily_capacity_hours} ({b.capacity_source})
                      </td>
                      <td>{b.projected_queue_days}</td>
                      <td>{b.utilization_status}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}

        {!promiseResult && leadTimeTiers.length > 0 && (
          <div className="fq-table-wrap">
            <table>
              <caption>Saved lead-time tiers</caption>
              <thead>
                <tr>
                  <th>Tier</th>
                  <th>Business days</th>
                  <th>Promised date</th>
                  <th>Surcharge</th>
                  <th>Selling price</th>
                </tr>
              </thead>
              <tbody>
                {leadTimeTiers.map(tier => (
                  <tr key={tier.tier_code}>
                    <td>{tier.label}</td>
                    <td>{tier.business_days}</td>
                    <td>{tier.promised_date}</td>
                    <td>+{tier.rush_surcharge_pct}%</td>
                    <td>{money(tier.selling_price, tier.currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <Section
        title="Persisted quantity-break tiers"
        description="Compute and persist customer quantity breaks against the deterministic cost engine."
      >
        <div className="fq-row">
          <TextField
            label="Quantity breaks"
            value={qtyInput}
            onChange={setQtyInput}
            placeholder="e.g. 1, 10, 25, 100"
          />
          <button
            type="button"
            className="fq-btn fq-btn-secondary"
            disabled={computingQty || busy || plan.roots.length !== 1}
            onClick={() => void computeTiers()}
          >
            <Layers size={15} />
            {computingQty ? 'Computing…' : 'Compute quantity tiers'}
          </button>
        </div>
        {plan.roots.length !== 1 && (
          <p className="fq-hint">Specify exactly one top-level root assembly in Assembly & demand to compute quantity breaks.</p>
        )}

        {quantityTiers.length > 0 ? (
          <div className="fq-table-wrap">
            <table>
              <caption>
                <TrendingUp size={14} /> Quantity-break schedule ({plan.currency})
              </caption>
              <thead>
                <tr>
                  <th>Quantity</th>
                  <th>Lot cost</th>
                  <th>Lot selling price</th>
                  <th>Unit price</th>
                  <th>Readiness</th>
                </tr>
              </thead>
              <tbody>
                {quantityTiers.map((tier, idx) => (
                  <tr key={`${tier.quantity}-${idx}`}>
                    <td>{tier.quantity}</td>
                    <td>{money(tier.total_cost, tier.currency)}</td>
                    <td>{money(tier.selling_price, tier.currency)}</td>
                    <td>{money(tier.unit_price, tier.currency)}</td>
                    <td>{tier.can_approve ? 'Checks complete' : `${tier.blocking_issue_count} blockers`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>No quantity-break tiers persisted yet.</Empty>
        )}
      </Section>
    </>
  );
}
