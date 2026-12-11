import type {
  PartChangeEntry,
  PartChangeEvent,
  PartChangeEventKind,
  PartChangeKind,
  PartChangeScope,
  PartChangeStatus,
} from '../types/partChange';
import { formatCentralDate } from './centralTime';

export const PART_CHANGE_KIND_LABELS: Record<PartChangeKind, string> = {
  engineering_change: 'Engineering change',
  floor_suggestion: 'Floor suggestion',
};

export const ENGINEERING_CHANGE_STATUSES: PartChangeStatus[] = [
  'recorded',
  'verified',
  'needs_reconfirmation',
  'superseded',
  'withdrawn',
];

export const FLOOR_SUGGESTION_STATUSES: PartChangeStatus[] = [
  'open',
  'under_review',
  'approved',
  'rejected',
  'implemented',
];

export const PART_CHANGE_STATUS_LABELS: Record<PartChangeStatus, string> = {
  recorded: 'Recorded',
  verified: 'Verified',
  needs_reconfirmation: 'Needs re-confirmation',
  superseded: 'Superseded',
  withdrawn: 'Withdrawn',
  open: 'Open',
  under_review: 'Under review',
  approved: 'Approved',
  rejected: 'Rejected',
  implemented: 'Implemented',
};

export const PART_CHANGE_SCOPE_LABELS: Record<PartChangeScope, string> = {
  all_units: 'All future units',
  this_unit_only: 'This unit only',
};

export const PART_CHANGE_EVENT_LABELS: Record<PartChangeEventKind, string> = {
  recorded: 'Recorded',
  edited: 'Edited',
  status_changed: 'Status changed',
  responded: 'Response',
  verified: 'Verified in production',
  reconfirmed: 'Re-confirmed',
  imported: 'Imported from the change-log workbook',
  withdrawn: 'Withdrawn',
};

/** Suggestions engineering still has to decide. */
export const OPEN_SUGGESTION_STATUSES: PartChangeStatus[] = ['open', 'under_review'];
/** Engineering changes nobody has yet confirmed on a real unit. */
export const UNVERIFIED_CHANGE_STATUSES: PartChangeStatus[] = ['recorded', 'needs_reconfirmation'];

export function countStatuses(
  counts: Partial<Record<PartChangeStatus, number>> | null | undefined,
  statuses: PartChangeStatus[]
): number {
  if (!counts) return 0;
  return statuses.reduce((sum, status) => sum + (counts[status] ?? 0), 0);
}

/** `occurred_on` is a DATE: pin it to midday UTC so the Central rendering never shifts the day. */
export function formatChangeDate(value: string | null | undefined): string {
  if (!value) return '—';
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? formatCentralDate(`${value}T12:00:00Z`) : formatCentralDate(value);
}

/** Who wrote the entry: the user, or the workbook initials marked as imported. */
export function changeAuthorLabel(entry: Pick<PartChangeEntry, 'author_name' | 'legacy_initials'>): string {
  if (entry.author_name) return entry.author_name;
  if (entry.legacy_initials) return `${entry.legacy_initials} (imported)`;
  return 'Unknown';
}

export function eventActorLabel(event: Pick<PartChangeEvent, 'actor_name' | 'legacy_initials'>): string {
  if (event.actor_name) return event.actor_name;
  if (event.legacy_initials) return `${event.legacy_initials} (imported)`;
  return 'Unknown';
}

/** `CL-0001` — the server's label format, for an id the response carries without its label. */
export function changeEntryLabel(id: number): string {
  return `CL-${String(id).padStart(4, '0')}`;
}

/** The entry's summary, or the first line of its description when no title was given. */
export function changeEntryTitle(entry: Pick<PartChangeEntry, 'title' | 'description'>): string {
  if (entry.title && entry.title.trim()) return entry.title;
  const firstLine = (entry.description || '').split('\n')[0].trim();
  return firstLine.length > 120 ? `${firstLine.slice(0, 117)}…` : firstLine;
}

/**
 * "Item 7-1 · ZZ-100-TEST-A-7-1 (Rev 0)" — what the entry is about, or the whole unit. The
 * component's revision is the snapshot taken when the entry was recorded, shown only when present.
 */
export function changeItemLabel(
  entry: Pick<PartChangeEntry, 'find_number' | 'component_part_number' | 'component_revision'>
): string {
  if (!entry.find_number && !entry.component_part_number) return 'Whole unit';
  const revision = entry.component_revision?.trim();
  const component = entry.component_part_number
    ? `${entry.component_part_number}${revision ? ` (Rev ${revision})` : ''}`
    : '';
  return [entry.find_number ? `Item ${entry.find_number}` : '', component].filter(Boolean).join(' · ');
}
