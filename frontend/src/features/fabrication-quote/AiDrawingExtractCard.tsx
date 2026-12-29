import React, { useState } from 'react';
import { AlertTriangle, CheckCircle2, ShieldAlert, Sparkles } from 'lucide-react';
import { fabricationQuoteApi } from './api';
import { Toggle } from './components';
import { readableError } from './model';
import type { AiApplySection, AiDrawingApplyResponse, AiDrawingExtractResponse } from './types';

interface Props {
  quoteId: number;
  fileId: number;
  fileName: string;
  revision?: number;
  hasCustomer: boolean;
  editable: boolean;
  canApply: boolean;
  busy: boolean;
  onApplied?: (response: AiDrawingApplyResponse) => void;
}

const ALL_SECTIONS: { id: AiApplySection; label: string }[] = [
  { id: 'title_block', label: 'Title block (part # / rev)' },
  { id: 'material_note', label: 'Material & thickness spec' },
  { id: 'forming', label: 'Forming / bend hits' },
  { id: 'welds', label: 'Weld callouts' },
  { id: 'hardware', label: 'Hardware callouts' },
  { id: 'outside_processes', label: 'Outside finishing / Nadcap' },
  { id: 'gdt_and_tolerances', label: 'GD&T & tight tolerances' },
];

export function AiDrawingExtractCard({
  quoteId,
  fileId,
  fileName,
  revision,
  hasCustomer,
  editable,
  canApply,
  busy,
  onApplied,
}: Props) {
  const [extracting, setExtracting] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState('');
  const [escalateOpus, setEscalateOpus] = useState(false);
  const [confirmNonItar, setConfirmNonItar] = useState(false);
  const [result, setResult] = useState<AiDrawingExtractResponse | null>(null);
  const [selected, setSelected] = useState<AiApplySection[]>(ALL_SECTIONS.map(s => s.id));
  const [autoCompleteOnApply, setAutoCompleteOnApply] = useState(true);

  const toggleSection = (sec: AiApplySection) => {
    setSelected(prev => (prev.includes(sec) ? prev.filter(s => s !== sec) : [...prev, sec]));
  };

  const runExtract = async () => {
    if (extracting || busy) return;
    setExtracting(true);
    setError('');
    try {
      const resp = await fabricationQuoteApi.aiExtractDrawing(quoteId, fileId, {
        max_pages: 100,
        confidence_threshold: 0.8,
        escalate_reasoning: escalateOpus,
        confirm_non_export_controlled: confirmNonItar,
      });
      setResult(resp);
    } catch (e) {
      setError(readableError(e));
    } finally {
      setExtracting(false);
    }
  };

  const runApply = async () => {
    if (!result || !revision || !canApply || applying || busy || !selected.length) return;
    setApplying(true);
    setError('');
    try {
      const resp = await fabricationQuoteApi.applyAiDrawingExtract(quoteId, fileId, {
        expected_revision: revision,
        extract_token: result.extract_token,
        sections: selected,
        auto_complete: autoCompleteOnApply,
        accept_reviewed: autoCompleteOnApply,
      });
      setResult(null);
      onApplied?.(resp);
    } catch (e) {
      setError(readableError(e));
    } finally {
      setApplying(false);
    }
  };

  return (
    <div className="fq-subcard" style={{ marginTop: 10 }}>
      <div className="fq-section-heading" style={{ marginBottom: 6 }}>
        <div>
          <strong>AI blueprint extractor (bounded Claude PDF vision)</strong>
          <p className="fq-hint">
            Guarded by company AI egress, ITAR/CUI customer registry, and live PDF text scan (analyzes all pages up to
            100 pages / 20 MiB). Ungrounded or low-confidence claims are automatically abstained; nothing is marked
            reviewed.
          </p>
        </div>
      </div>

      <div className="fq-grid fq-grid-2">
        <Toggle
          label="Escalate complex drawing to Claude Opus reasoning tier"
          checked={escalateOpus}
          onChange={setEscalateOpus}
        />
        {!hasCustomer && (
          <Toggle
            label="Confirm this unassigned-customer PDF is commercial / non-ITAR / non-CUI"
            checked={confirmNonItar}
            onChange={setConfirmNonItar}
          />
        )}
      </div>

      <div className="fq-actions" style={{ marginTop: 8 }}>
        <button
          type="button"
          className="fq-btn fq-btn-secondary"
          disabled={extracting || busy || (!hasCustomer && !confirmNonItar)}
          onClick={() => void runExtract()}
        >
          <Sparkles size={14} />
          {extracting ? `Extracting ${fileName}…` : 'Extract blueprint specs with AI'}
        </button>
      </div>

      {error && (
        <div className="fq-alert" role="alert" style={{ marginTop: 8 }}>
          <ShieldAlert size={15} /> {error}
        </div>
      )}

      {result && (
        <div style={{ marginTop: 10 }} role="region" aria-label={`AI extraction findings for ${fileName}`}>
          <div className="fq-fact-grid">
            <div>
              <span>Model / tier</span>
              <strong>
                {result.model} ({result.tier})
              </strong>
            </div>
            <div>
              <span>Pages analyzed</span>
              <strong>
                {result.pages_analyzed} of {result.total_pages}
                {result.truncated_pages ? ' (capped)' : ''}
              </strong>
            </div>
            <div>
              <span>Est. AI cost</span>
              <strong>{result.usage.estimated_cost_usd ? `$${result.usage.estimated_cost_usd}` : '—'}</strong>
            </div>
          </div>

          {result.extraction.visual_export_control_detected && (
            <div className="fq-alert" role="alert">
              <ShieldAlert size={15} /> Visual export-control stamp detected on drawing — halt external sharing and
              verify ITAR/EAR/CUI classification immediately.
            </div>
          )}

          {result.extraction.cad_conflicts.length > 0 && (
            <div className="fq-alert" role="alert">
              <AlertTriangle size={15} /> CAD geometry conflict:{' '}
              {result.extraction.cad_conflicts
                .map(c => `${c.field} AI=${c.ai_value_mm} mm vs CAD=${c.cad_value_mm} mm (${c.relative_diff_pct}% diff)`)
                .join('; ')}
            </div>
          )}

          {result.extraction.warnings.length > 0 && (
            <ul className="fq-findings">
              {result.extraction.warnings.map((w, idx) => (
                <li key={idx}>
                  <span>{w}</span>
                </li>
              ))}
            </ul>
          )}

          <div className="fq-fact-grid" style={{ marginTop: 8 }}>
            <div>
              <span>Title block</span>
              <strong>
                {[
                  result.extraction.title_block.part_number.status === 'proposed'
                    ? result.extraction.title_block.part_number.value
                    : null,
                  result.extraction.title_block.revision.status === 'proposed'
                    ? `Rev ${result.extraction.title_block.revision.value}`
                    : null,
                ]
                  .filter(Boolean)
                  .join(' · ') || 'None grounded'}
              </strong>
            </div>
            <div>
              <span>Material</span>
              <strong>
                {result.extraction.material?.status === 'proposed'
                  ? `${result.extraction.material.alloy || result.extraction.material.material_family || '—'} ${
                      result.extraction.material.thickness_status === 'proposed' &&
                      result.extraction.material.thickness_mm
                        ? `(${result.extraction.material.thickness_mm} mm)`
                        : ''
                    }`
                  : 'None grounded'}
              </strong>
            </div>
            <div>
              <span>Processes & hardware</span>
              <strong>
                {result.extraction.forming?.status === 'proposed'
                  ? `${result.extraction.forming.bend_count ?? 0} bends · `
                  : ''}
                {result.extraction.welds.filter(w => w.status === 'proposed').length} weld(s) ·{' '}
                {result.extraction.hardware.filter(h => h.status === 'proposed').length} hw ·{' '}
                {result.extraction.outside_processes.filter(o => o.status === 'proposed').length} outside ·{' '}
                {result.extraction.gdt_and_tolerances.filter(g => g.status === 'proposed').length} GD&amp;T
              </strong>
            </div>
          </div>

          {result.extraction.abstained_fields.length > 0 && (
            <details className="fq-details" open>
              <summary>
                Abstained / ungrounded claims ({result.extraction.abstained_fields.length}) — withheld from apply
              </summary>
              <ul className="fq-findings">
                {result.extraction.abstained_fields.map((a, idx) => (
                  <li key={idx}>
                    <strong>{a.field}</strong>
                    <span>
                      Candidate: {String(a.candidate_value)} (conf {Math.round(a.confidence * 100)}%) — {a.reason}
                    </span>
                  </li>
                ))}
              </ul>
            </details>
          )}

          {editable && revision && (
            <div style={{ marginTop: 10 }}>
              <p className="fq-hint">Select grounded sections to apply as unreviewed draft items:</p>
              <div className="fq-grid fq-grid-3">
                {ALL_SECTIONS.map(sec => (
                  <label key={sec.id} className="fq-toggle">
                    <input
                      type="checkbox"
                      checked={selected.includes(sec.id)}
                      onChange={() => toggleSection(sec.id)}
                    />
                    <span>{sec.label}</span>
                  </label>
                ))}
              </div>
              <div style={{ marginTop: 8 }}>
                <Toggle
                  label="AI auto-price missing inputs & accept grounded reviews on apply (skip manual checkboxes)"
                  checked={autoCompleteOnApply}
                  onChange={setAutoCompleteOnApply}
                />
              </div>
              <div className="fq-actions" style={{ marginTop: 8 }}>
                <button
                  type="button"
                  className="fq-btn fq-btn-primary"
                  disabled={!canApply || applying || busy || !selected.length}
                  onClick={() => void runApply()}
                >
                  <CheckCircle2 size={14} />
                  {applying
                    ? 'Applying grounded findings…'
                    : autoCompleteOnApply
                      ? 'Apply, AI-price & clear reviews'
                      : 'Apply selected grounded findings to draft'}
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
