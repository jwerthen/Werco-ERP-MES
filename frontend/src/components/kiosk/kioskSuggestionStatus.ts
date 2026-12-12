/**
 * Floor-facing status chip for an operator's own suggestion (Unit Change Log PR 8). Kiosk chips
 * are hand-styled with `fd-*` tokens (not `StatusBadge`), and the words are the floor's, not the
 * office's: `open` reads "Sent" and `rejected` reads "Not adopted".
 *
 * Withdrawn and superseded are engineering-change statuses only — a suggestion ends rejected or
 * implemented — so they are deliberately absent; an unknown status renders its own words, muted.
 */
export interface KioskSuggestionStatusStyle {
  label: string;
  /** Border + background + text classes, written out in full so Tailwind sees them. */
  className: string;
}

export const KIOSK_SUGGESTION_STATUS: Record<string, KioskSuggestionStatusStyle> = {
  open: { label: 'Sent', className: 'border-fd-blue/50 bg-fd-blue/10 text-fd-blue' },
  under_review: { label: 'Under review', className: 'border-fd-amber/50 bg-fd-amber/10 text-fd-amber' },
  approved: { label: 'Approved', className: 'border-fd-green/50 bg-fd-green/10 text-fd-green' },
  rejected: { label: 'Not adopted', className: 'border-fd-line bg-fd-sunken text-fd-mute' },
  implemented: { label: 'Implemented', className: 'border-fd-green/50 bg-fd-green/10 text-fd-green' },
};

const UNKNOWN_STYLE = 'border-fd-line bg-fd-sunken text-fd-mute';

export function kioskSuggestionStatus(status: string | null | undefined): KioskSuggestionStatusStyle {
  if (status && Object.prototype.hasOwnProperty.call(KIOSK_SUGGESTION_STATUS, status)) {
    return KIOSK_SUGGESTION_STATUS[status];
  }
  const words = (status || '').replace(/_/g, ' ').trim();
  return { label: words ? words.charAt(0).toUpperCase() + words.slice(1) : 'Unknown', className: UNKNOWN_STYLE };
}
