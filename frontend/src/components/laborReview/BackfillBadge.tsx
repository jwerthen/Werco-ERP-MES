/**
 * BackfillBadge — the Labor Review "Backfill" badge (owner ruling B, 2026-12-07).
 *
 * The server derives `backfill_detected` / `backfill_signal` on every read: the entry was
 * recorded after the work (sheets or pieces booked in a near-zero clock). Such an entry is
 * approvable by the basic checks, never used for learning, and never in "Needs you" on that
 * account — so the badge is informational, in the same neutral chip styling as the routine
 * Overlap and Back-entered flags, never the amber/red of a flag that needs a person.
 *
 * It is NOT the `backfill` review flag ("Back-entered"), which marks a `source` paper
 * back-entry or import; one entry can carry both.
 *
 * Accessibility: the description rides an `sr-only` span (a `title` alone is not read
 * reliably), and the same text is the hover title for sighted users.
 *
 * Pure display: it reads only the server's fields and never re-derives the signal.
 */
import React from 'react';
import type { LaborBackfillSignal, LaborReviewEntry } from '../../types/laborReview';

export const BACKFILL_BADGE_LABEL = 'Backfill';

/** The fixed meaning of the badge, whatever the signal. */
export const BACKFILL_DESCRIPTION = 'Recorded after the work — not used for learning.';

/** Short signal names (also the CSV "Backfill" column). */
export const BACKFILL_SIGNAL_LABELS: Record<LaborBackfillSignal, string> = {
  laser_instant: 'Laser nest closed instantly',
  far_below_learned: 'Far below the learned time',
  quick_chain: 'Quick chain of entries',
};

/** Why the signal fired, in the server's thresholds (`schemas/labor_review.py`). */
export const BACKFILL_SIGNAL_DETAILS: Record<LaborBackfillSignal, string> = {
  laser_instant: 'A laser nest closed in under 2 minutes and under 1 minute per sheet.',
  far_below_learned: 'Under 10% of the learned time per unit.',
  quick_chain:
    'One of 3 or more quick entries by the same person on different operations, clocked in within 10 minutes.',
};

const signalLabel = (signal: string | null | undefined): string | null =>
  signal ? (BACKFILL_SIGNAL_LABELS[signal as LaborBackfillSignal] ?? signal) : null;

/** The badge's full description: the fixed meaning plus why this entry matched. */
export function backfillDescription(signal: string | null | undefined): string {
  const detail = signal ? BACKFILL_SIGNAL_DETAILS[signal as LaborBackfillSignal] : undefined;
  return detail ? `${BACKFILL_DESCRIPTION} ${detail}` : BACKFILL_DESCRIPTION;
}

/** CSV cell: "Backfill — Laser nest closed instantly", or '' when not detected. */
export function backfillCsvText(entry: Pick<LaborReviewEntry, 'backfill_detected' | 'backfill_signal'>): string {
  if (entry.backfill_detected !== true) return '';
  const label = signalLabel(entry.backfill_signal);
  return label ? `${BACKFILL_BADGE_LABEL} — ${label}` : BACKFILL_BADGE_LABEL;
}

export const BACKFILL_BADGE_CLASS =
  'inline-flex items-center rounded-sm border border-fd-line bg-slate-800/60 px-1.5 py-0.5 text-[11px] font-medium text-slate-300';

export interface BackfillBadgeProps {
  entry: Pick<LaborReviewEntry, 'id' | 'backfill_detected' | 'backfill_signal'>;
}

export function BackfillBadge({ entry }: BackfillBadgeProps) {
  if (entry.backfill_detected !== true) return null;
  const description = backfillDescription(entry.backfill_signal);
  return (
    <span className={BACKFILL_BADGE_CLASS} title={description} data-testid={`backfill-badge-${entry.id}`}>
      {BACKFILL_BADGE_LABEL}
      <span className="sr-only">: {description}</span>
    </span>
  );
}

export default BackfillBadge;
