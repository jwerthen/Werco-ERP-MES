import { isMaterialSupplyPartType } from './catalogGroups';

/** What a planner can store. Empty string is unset, which is not a mode. */
export type ReleaseModeChoice = '' | 'batch' | 'skip';

const SKIP_LINE_TYPES = new Set(['hardware', 'consumable', 'reference']);
const SKIP_SOURCING = new Set(['customer_supplied', 'outsourced']);

/**
 * Starting value for a NEW line only. Never applied to a line that already exists,
 * and never by the server. A manufactured component, including a laser blank, stays unset.
 */
export function suggestedReleaseMode(input: {
  itemType?: string | null;
  lineType?: string | null;
  sourcing?: string | null;
}): 'skip' | null {
  const itemType = (input.itemType || '').toLowerCase();
  const lineType = (input.lineType || '').toLowerCase();
  const sourcing = (input.sourcing || '').toLowerCase();
  if (itemType === 'buy') return 'skip';
  if (SKIP_LINE_TYPES.has(lineType)) return 'skip';
  if (SKIP_SOURCING.has(sourcing)) return 'skip';
  return null;
}

export function releasePayload(
  mode: string,
  group: string
): { release_mode: 'batch' | 'skip' | null; release_group: string | null } {
  if (mode === 'batch') {
    const trimmed = group.trim();
    return { release_mode: 'batch', release_group: trimmed ? trimmed : null };
  }
  if (mode === 'skip') return { release_mode: 'skip', release_group: null };
  return { release_mode: null, release_group: null };
}

type ReleaseDraft = {
  item_type: string;
  line_type: string;
  release_mode: string;
  release_group: string;
};

/**
 * Item type follows the selected part (a material-supply part is buy). The release
 * suggestion is applied only while the planner has not touched Release.
 */
export function stampNewLineRelease<T extends ReleaseDraft>(
  draft: T,
  part: { part_type?: string; customer_supplied?: boolean } | null | undefined,
  releaseTouched: boolean
): T {
  const itemType = part ? (isMaterialSupplyPartType(part.part_type) ? 'buy' : 'make') : draft.item_type;
  const next = { ...draft, item_type: itemType };
  if (releaseTouched) return next;
  const suggested = suggestedReleaseMode({
    itemType,
    lineType: draft.line_type,
    sourcing: part?.customer_supplied ? 'customer_supplied' : null,
  });
  return { ...next, release_mode: suggested ?? '', release_group: '' };
}
