/**
 * LaborAiVerdictCell — the Labor Review "Labor AI" column.
 *
 * Shows Labor AI's read of one time entry: a badge for the EFFECTIVE verdict (what every
 * view, count and alert uses — an `auto_closable` entry reads "Needs you" while
 * auto-close is off), the templated explanation, and who-did-what chips for entries
 * Labor AI itself closed or approved.
 *
 * Accessibility: the visible explanation is one truncated line for sighted scanning,
 * so the FULL text always rides an `sr-only` span — a screen reader never gets the
 * truncation. Sighted users expand it with a real button carrying `aria-expanded`.
 *
 * Pure display: it reads only the server's fields and never re-derives a verdict.
 */
import React, { useId, useState } from 'react';
import { StatusBadge } from '../ui';
import { variantClass } from '../../utils/statusColors';
import { formatCentralDateTime } from '../../utils/centralTime';
import type { LaborAiAssessment, LaborAiVerdict } from '../../types/laborAi';
import type { LaborReviewEntry } from '../../types/laborReview';

/** The human label for each effective verdict. */
export const VERDICT_LABELS: Record<LaborAiVerdict, string> = {
  auto_approvable: 'Looks right',
  auto_closable: 'Will close',
  needs_review: 'Needs you',
  no_opinion: '—',
};

/** `StatusBadge` colorMap keyed by LABEL (the badge's `status`), classes from statusColors. */
export const VERDICT_COLOR_MAP: Record<string, string> = {
  'Looks right': variantClass.green,
  'Will close': variantClass.blue,
  'Needs you': variantClass.amber,
  '—': variantClass.slate,
};

/** One sentence for CSV / screen readers: "Needs you — {explanation}". */
export function verdictSummary(assessment: LaborAiAssessment | null | undefined): string {
  if (!assessment) return '';
  const label = VERDICT_LABELS[assessment.effective_verdict] ?? assessment.effective_verdict;
  return assessment.explanation ? `${label} — ${assessment.explanation}` : label;
}

const CHIP_CLASS =
  'inline-flex items-center rounded-sm border border-fd-blue/50 bg-fd-blue/10 px-1.5 py-0.5 text-[11px] font-medium text-sky-200';

export interface LaborAiVerdictCellProps {
  entry: Pick<LaborReviewEntry, 'id' | 'labor_ai' | 'clock_out_source' | 'approval_source'>;
}

export function LaborAiVerdictCell({ entry }: LaborAiVerdictCellProps) {
  const explanationId = useId();
  const [expanded, setExpanded] = useState(false);
  const assessment = entry.labor_ai ?? null;
  const closedByLaborAi = entry.clock_out_source === 'labor_ai' || assessment?.closed_by_labor_ai === true;
  const approvedByLaborAi = entry.approval_source === 'labor_ai' || assessment?.approved_by_labor_ai === true;

  const chips = (
    <>
      {approvedByLaborAi && <span className={CHIP_CLASS}>Approved by Labor AI</span>}
      {closedByLaborAi && <span className={CHIP_CLASS}>Closed by Labor AI (estimated)</span>}
    </>
  );

  if (!assessment) {
    if (!closedByLaborAi && !approvedByLaborAi) return <span className="text-slate-500">—</span>;
    return <div className="flex flex-wrap gap-1">{chips}</div>;
  }

  const label = VERDICT_LABELS[assessment.effective_verdict] ?? '—';
  const explanation = assessment.explanation?.trim() ?? '';
  const dueText =
    assessment.will_act_automatically && assessment.action_due_at
      ? `Labor AI acts ${formatCentralDateTime(assessment.action_due_at)}`
      : null;

  const suggestedText = assessment.suggested_clock_out
    ? `${assessment.suggestion_action === 'correct' ? 'Suggested correction: ' : 'Suggested clock-out: '}${formatCentralDateTime(
        assessment.suggested_clock_out
      )}`
    : null;

  // Compact by default (the Review table fits the screen): the badge line, then ONE line of
  // explanation with its Show more beside it, then the suggestion / due time if any.
  return (
    <div className="min-w-0 space-y-0.5" data-testid={`labor-ai-cell-${entry.id}`}>
      <div className="flex flex-wrap items-center gap-1 whitespace-nowrap">
        <StatusBadge status={label} colorMap={VERDICT_COLOR_MAP} />
        {chips}
      </div>
      {explanation && (
        <div
          className={`text-[11px] leading-snug text-slate-300 ${expanded ? '' : 'flex min-w-0 items-baseline gap-1'}`}
        >
          {expanded ? (
            <p id={explanationId}>{explanation}</p>
          ) : (
            <>
              <p aria-hidden="true" className="min-w-0 flex-1 truncate" title={explanation}>
                {explanation}
              </p>
              <span className="sr-only">{explanation}</span>
            </>
          )}
          <button
            type="button"
            className={`shrink-0 whitespace-nowrap text-[11px] text-fd-link hover:text-sky-200 ${expanded ? 'mt-0.5' : ''}`}
            aria-expanded={expanded}
            aria-controls={expanded ? explanationId : undefined}
            onClick={() => setExpanded(value => !value)}
          >
            {expanded ? 'Show less' : 'Show more'}
            <span className="sr-only"> of the Labor AI explanation</span>
          </button>
        </div>
      )}
      {suggestedText && (
        <div
          className="truncate whitespace-nowrap text-[11px] tabular-nums text-sky-200"
          title={suggestedText}
          data-testid={`labor-ai-suggested-${entry.id}`}
        >
          {suggestedText}
        </div>
      )}
      {dueText && (
        <div className="truncate whitespace-nowrap text-[11px] text-slate-400" title={dueText}>
          {dueText}
        </div>
      )}
    </div>
  );
}

export default LaborAiVerdictCell;
