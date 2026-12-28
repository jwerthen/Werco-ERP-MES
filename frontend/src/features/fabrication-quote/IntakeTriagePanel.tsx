import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  ClipboardCheck,
  Copy,
  RefreshCw,
  ShieldAlert,
  Sparkles,
} from 'lucide-react';
import { fabricationQuoteApi } from './api';
import { Card, Empty, Section, SelectField, TextField, Toggle } from './components';
import { readableError } from './model';
import type { AutoDraftApplyResponse, IntakeTriageReport, QuoteWorkspaceTab } from './types';

interface Props {
  quoteId: number;
  revision: number;
  editable: boolean;
  canApply: boolean;
  busy: boolean;
  onAutoDraftApplied: (response: AutoDraftApplyResponse) => void;
  onNavigateTab: (tab: QuoteWorkspaceTab) => void;
}

const levelClass: Record<IntakeTriageReport['triage_level'], string> = {
  L0: 'fq-triage-l0',
  L1: 'fq-triage-l1',
  L2: 'fq-triage-l2',
  L3: 'fq-triage-l3',
};

const tabLabels: Record<QuoteWorkspaceTab, string> = {
  assembly: 'Assembly',
  processes: 'Processes',
  material: 'Material',
  hardware: 'Hardware',
  sources: 'Sources',
  triage: 'Triage',
  review: 'Review',
  commercial: 'Commercial',
  history: 'History',
};

export function IntakeTriagePanel({
  quoteId,
  revision,
  editable,
  canApply,
  busy,
  onAutoDraftApplied,
  onNavigateTab,
}: Props) {
  const [report, setReport] = useState<IntakeTriageReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [applying, setApplying] = useState(false);
  const [defaultQty, setDefaultQty] = useState('1');
  const [mode, setMode] = useState<'merge' | 'replace_unreviewed'>('merge');
  const [includeAssumptions, setIncludeAssumptions] = useState(true);
  const [copied, setCopied] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const data = await fabricationQuoteApi.intakeTriage(quoteId);
      setReport(data);
    } catch (e) {
      setError(readableError(e));
    } finally {
      setLoading(false);
    }
  }, [quoteId]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    void fabricationQuoteApi
      .intakeTriage(quoteId)
      .then(data => {
        if (active) setReport(data);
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
  }, [quoteId, revision]);

  const applyAutoDraft = async () => {
    if (!canApply || applying || busy) return;
    const qtyNum = Number(defaultQty);
    if (!Number.isFinite(qtyNum) || qtyNum <= 0) {
      setError('Enter a positive default quantity before generating an auto-draft.');
      return;
    }
    setApplying(true);
    setError('');
    try {
      const response = await fabricationQuoteApi.applyAutoDraft(quoteId, {
        expected_revision: revision,
        default_quantity: defaultQty.trim(),
        include_assumptions: includeAssumptions,
        mode,
      });
      setReport(response.triage);
      onAutoDraftApplied(response);
    } catch (e) {
      setError(readableError(e));
    } finally {
      setApplying(false);
    }
  };

  const copyClarification = async () => {
    if (!report) return;
    const text = `Subject: ${report.clarification_draft.subject}\n\n${report.clarification_draft.plain_text_body}`;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        setCopied(true);
        window.setTimeout(() => setCopied(false), 2500);
      }
    } catch {
      setError('Could not copy automatically. Select and copy the draft text below.');
    }
  };

  if (loading && !report) {
    return (
      <Section title="RFQ intake triage" description="Classifying source files across the L0–L3 auto-quote ladder.">
        <Empty>Running deterministic intake triage…</Empty>
      </Section>
    );
  }

  return (
    <>
      <Section
        title="RFQ intake triage (L0–L3)"
        description="Deterministic geometry, compliance, and special-process triage. Nothing is marked reviewed automatically."
        action={
          <button
            type="button"
            className="fq-btn fq-btn-secondary"
            disabled={loading || busy || applying}
            onClick={() => void load()}
          >
            <RefreshCw size={14} />
            Refresh triage
          </button>
        }
      >
        {error && (
          <div className="fq-alert" role="alert">
            {error}
          </div>
        )}

        {report && (
          <>
            <div className={`fq-triage-banner ${levelClass[report.triage_level]}`}>
              <div className="fq-triage-banner-head">
                <span className="fq-triage-badge">{report.triage_level}</span>
                <div>
                  <h3>{report.triage_label}</h3>
                  <p>{report.triage_description}</p>
                </div>
              </div>
              {report.cloud_ai_blocked && (
                <div className="fq-triage-hardstop" role="alert">
                  <ShieldAlert size={16} />
                  <span>
                    Export-control cues detected — cloud AI routing is blocked. Confirm ITAR/EAR/CUI classification before
                    external sharing.
                  </span>
                </div>
              )}
            </div>

            <div className="fq-fact-grid">
              <div>
                <span>Source files</span>
                <strong>{report.summary_metrics.source_file_count}</strong>
              </div>
              <div>
                <span>Geometry candidates</span>
                <strong>
                  {report.summary_metrics.geometry_candidate_count} ({report.summary_metrics.clean_flat_blank_count} clean flat)
                </strong>
              </div>
              <div>
                <span>Gates / review tasks</span>
                <strong>
                  {report.summary_metrics.hard_stop_count + report.summary_metrics.blocking_gate_count} blocking ·{' '}
                  {report.summary_metrics.review_task_count} tasks
                </strong>
              </div>
            </div>

            <Card title="Auto-draft estimate from sources">
              <p className="fq-hint">
                Pre-populates unreviewed parts, BOM occurrences, layer-filtered laser cut candidates, form-review
                placeholders, and compliance gate assumptions. Existing human-reviewed items are never overwritten;
                rates and speeds remain blank for estimator review.
              </p>
              <fieldset disabled={!editable || busy || applying}>
                <div className="fq-grid fq-grid-3">
                  <TextField
                    label="Default draft quantity"
                    value={defaultQty}
                    onChange={setDefaultQty}
                    placeholder="1"
                    hint="Estimator must still verify RFQ quantities."
                  />
                  <SelectField
                    label="Draft merge mode"
                    value={mode}
                    onChange={val => setMode(val as 'merge' | 'replace_unreviewed')}
                    options={[
                      { value: 'merge', label: 'Merge new candidates only' },
                      { value: 'replace_unreviewed', label: 'Refresh unreviewed auto-draft items' },
                    ]}
                  />
                  <Toggle
                    label="Add compliance/technical gates as unreviewed assumptions"
                    checked={includeAssumptions}
                    onChange={setIncludeAssumptions}
                  />
                </div>
              </fieldset>
              <div className="fq-actions">
                <button
                  type="button"
                  className="fq-btn fq-btn-primary"
                  disabled={!canApply || busy || applying || !report.auto_draft_ready}
                  onClick={() => void applyAutoDraft()}
                >
                  <Sparkles size={15} />
                  {applying ? 'Generating auto-draft…' : 'Generate auto-draft from sources'}
                </button>
                {!canApply && editable && (
                  <span className="fq-hint">Save current edits first before applying an auto-draft.</span>
                )}
                {!report.auto_draft_ready && (
                  <span className="fq-hint">Upload DXF, STEP, PDF, or CSV source files first.</span>
                )}
              </div>
            </Card>
          </>
        )}
      </Section>

      {report && (
        <Section
          title="Exception-first estimator review queue"
          description="Ordered by compliance hard stops, unreviewed source files, engineering gates, and unpriced costing inputs."
        >
          {!report.review_tasks.length ? (
            <div className="fq-success">
              <CheckCircle2 size={18} />
              No open intake or costing exceptions remain.
            </div>
          ) : (
            <ul className="fq-triage-tasks">
              {report.review_tasks.map(task => (
                <li key={task.id} className={`fq-triage-task fq-triage-sev-${task.severity}`}>
                  <div className="fq-triage-task-body">
                    <div className="fq-triage-task-meta">
                      <span className="fq-pill">{task.severity.replace('_', ' ')}</span>
                      <span>{task.category.replace('_', ' ')}</span>
                      <span>{task.code}</span>
                    </div>
                    <strong>{task.title}</strong>
                    <p>{task.detail}</p>
                  </div>
                  <button
                    type="button"
                    className="fq-btn fq-btn-secondary"
                    onClick={() => onNavigateTab(task.target_tab)}
                  >
                    Go to {tabLabels[task.target_tab]}
                    <ArrowUpRight size={14} />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Section>
      )}

      {report && report.gates.length > 0 && (
        <Section
          title="Compliance & engineering gates"
          description="Evidence-anchored findings detected across attached drawings, CAD geometry, and tables."
        >
          <ul className="fq-findings">
            {report.gates.map(gate => (
              <li key={gate.id}>
                <strong>
                  <AlertTriangle size={14} /> [{gate.min_level}] {gate.title}
                </strong>
                <span>{gate.message}</span>
                {gate.location && <small className="fq-hint">Source: {gate.location}</small>}
              </li>
            ))}
          </ul>
        </Section>
      )}

      {report && report.geometry_candidates.length > 0 && (
        <Section
          title="Deterministic CAD geometry candidates"
          description="Layer-filtered DXF cut paths and STEP prismatic/formed solids ready for review-gated drafting."
        >
          <div className="fq-table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Part candidate</th>
                  <th>Source</th>
                  <th>Qty / Occ.</th>
                  <th>Cut length (mm)</th>
                  <th>Pierces</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {report.geometry_candidates.map(cand => (
                  <tr key={cand.candidate_id}>
                    <td>
                      <strong>{cand.part_name}</strong>
                      {cand.excluded_layers.length > 0 && (
                        <div className="fq-hint">
                          Filtered non-cut layers: {cand.excluded_layers.join(', ')} (-{cand.excluded_layer_length_mm} mm)
                        </div>
                      )}
                    </td>
                    <td>
                      {cand.source_file_name} ({cand.kind.toUpperCase()})
                    </td>
                    <td>{cand.occurrence_count}</td>
                    <td>
                      {cand.cut_candidate_length_mm == null
                        ? 'Unfold required'
                        : cand.cut_candidate_length_mm.toLocaleString(undefined, { maximumFractionDigits: 3 })}
                    </td>
                    <td>{cand.candidate_pierces == null ? '—' : cand.candidate_pierces}</td>
                    <td>{cand.clean_flat_blank ? 'Flat candidate' : cand.flat_pattern_status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Section>
      )}

      {report && (
        <Section
          title="Customer clarification draft (RFI)"
          description="Auto-compiled customer-facing questions for missing units, unfolds, specs, or flowdowns. Internal rates and margins are never included."
          action={
            <button type="button" className="fq-btn fq-btn-secondary" onClick={() => void copyClarification()}>
              {copied ? <ClipboardCheck size={14} /> : <Copy size={14} />}
              {copied ? 'Copied draft' : 'Copy clarification email'}
            </button>
          }
        >
          <Card title={report.clarification_draft.subject}>
            {report.clarification_draft.questions.length > 0 && (
              <ol className="fq-triage-rfi-list">
                {report.clarification_draft.questions.map(q => (
                  <li key={q.id}>
                    <strong>
                      [{q.priority.toUpperCase()}] {q.file_ref ? `${q.file_ref} · ` : ''}
                      {q.question}
                    </strong>
                    <span className="fq-hint">{q.why_needed}</span>
                  </li>
                ))}
              </ol>
            )}
            <pre className="fq-page-text">{report.clarification_draft.plain_text_body}</pre>
          </Card>
        </Section>
      )}
    </>
  );
}
