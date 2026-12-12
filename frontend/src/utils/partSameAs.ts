/**
 * Same-as display helpers (Unit Change Log PR 10a). One place for the URL flag and the change-log
 * scope, so the Change Log tab and the Part page's status counts can never send different queries
 * (the overview counters link into the tab and must agree with it).
 */

import type { PartChangeListParams } from '../types/partChange';
import type { PartSameAsGroup } from '../types/partSameAs';

/** `?same_as=1` — "Include same-as parts" on the Change Log and Nests tabs. Survives reload. */
export const SAME_AS_PARAM = 'same_as';

export function readSameAsFlag(searchParams: URLSearchParams): boolean {
  return searchParams.get(SAME_AS_PARAM) === '1';
}

/** How many OTHER parts share this part's group (0 when ungrouped or unknown). */
export function sameAsSiblingCount(group: PartSameAsGroup | null | undefined): number {
  const members = group?.members ?? [];
  return members.length > 1 ? members.length - 1 : 0;
}

/**
 * The scope half of a per-part change-log read. `include_component` is always on (owner decision
 * Q9: an item part's log includes the changes recorded on its unit that name it); `include_same_as`
 * only when the toggle is on AND the part is grouped.
 */
export function changeLogScopeParams(
  includeSameAs: boolean
): Pick<PartChangeListParams, 'include_component' | 'include_same_as'> {
  return includeSameAs ? { include_component: true, include_same_as: true } : { include_component: true };
}

/** Whether a row came from a sibling (not the part on screen), and so carries a "from …" chip. */
export function siblingLabel(
  row: { member_part_id?: number | null; member_part_number?: string | null },
  partId: number
): string | null {
  if (row.member_part_id == null || row.member_part_id === partId) return null;
  return row.member_part_number || `part #${row.member_part_id}`;
}
