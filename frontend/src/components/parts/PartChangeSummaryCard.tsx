import React from 'react';
import type { PartChangeStatus } from '../../types/partChange';
import { OPEN_SUGGESTION_STATUSES, countStatuses } from '../../utils/partChangeLabels';

interface PartChangeSummaryCardProps {
  /** `status_counts` from the part's change log; null while unread or when the read failed. */
  counts: Partial<Record<PartChangeStatus, number>> | null;
  error?: boolean;
  /** Opens the Change Log tab filtered to these statuses (all revisions). */
  onOpen: (statuses: PartChangeStatus[]) => void;
}

/**
 * Overview → Change log: how many floor suggestions still wait for engineering, and how many
 * engineering changes nobody has verified on a unit yet. Each count opens the filtered tab.
 */
export function PartChangeSummaryCard({ counts, error = false, onOpen }: PartChangeSummaryCardProps) {
  const openSuggestions = countStatuses(counts, OPEN_SUGGESTION_STATUSES);
  const unverified = countStatuses(counts, ['recorded']);
  const reconfirm = countStatuses(counts, ['needs_reconfirmation']);

  const stat = (label: string, value: number, statuses: PartChangeStatus[], tone: string) => (
    <button
      type="button"
      onClick={() => onOpen(statuses)}
      className="flex min-w-0 flex-1 flex-col items-start border border-fd-line bg-fd-sunken px-3 py-2 text-left hover:border-fd-blue/50"
      aria-label={`${label}: ${value}`}
    >
      <span className={`text-xl font-semibold tabular-nums ${value > 0 ? tone : 'text-slate-500'}`}>{value}</span>
      <span className="text-xs text-slate-400">{label}</span>
    </button>
  );

  return (
    <section className="card !p-3" aria-labelledby="part-change-summary-title">
      <h3 id="part-change-summary-title" className="mb-2 text-base font-semibold text-white">
        Change log
      </h3>
      {error ? (
        <p className="text-sm text-slate-500">Change-log counts are unavailable right now.</p>
      ) : counts === null ? (
        <p className="text-sm text-slate-500" role="status">
          Loading…
        </p>
      ) : (
        <div className="flex flex-wrap gap-2">
          {stat('Open suggestions', openSuggestions, OPEN_SUGGESTION_STATUSES, 'text-fd-amber')}
          {stat('Changes awaiting verification', unverified, ['recorded'], 'text-fd-amber')}
          {reconfirm > 0 && stat('Need re-confirmation', reconfirm, ['needs_reconfirmation'], 'text-fd-red')}
        </div>
      )}
    </section>
  );
}

export default PartChangeSummaryCard;
