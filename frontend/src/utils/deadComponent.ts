/**
 * Dead BOM component lines (Unit Change Log PR 12b).
 *
 * A BOM line is "dead" when its component part is soft-deleted, inactive (retired), or not in the
 * active company. The server refuses to RELEASE a BOM with a dead line, and refuses to ACTIVATE one
 * (409, naming the lines); an already-active BOM is left alone and only shows the warning. These
 * helpers read the line's own flags, so every BOM view flags the same lines the server would name.
 *
 * Read-only presentation: nothing here gates a button. The server's 409 is the enforcement.
 */

import type { BOMItemPart, DeadComponentLine, DeadComponentReason } from '../types/engineering';

type ComponentFlags = Pick<BOMItemPart, 'is_deleted' | 'is_active'>;

/**
 * Why this line's component is dead, or `null` when it is live.
 *
 * - `component_part === null` is how the API renders a line whose part is not in this company (it
 *   is never named). `undefined` — a fixture or a view that never carried the part — is NOT read as
 *   foreign.
 * - The flags are optional: an API that predates them sends neither, and absent means live.
 * - `is_deleted` is tested first, because a soft-deleted part is also inactive.
 */
export function deadComponentReason(line: { component_part?: ComponentFlags | null }): DeadComponentReason | null {
  const part = line.component_part;
  if (part === null) return 'not_in_company';
  if (!part) return null;
  if (part.is_deleted === true) return 'deleted';
  if (part.is_active === false) return 'inactive';
  return null;
}

/** How many of these lines name a dead component. Single level only: a sub-assembly's lines are its own. */
export function countDeadComponentLines(
  lines: ReadonlyArray<{ component_part?: ComponentFlags | null }> | null | undefined
): number {
  if (!lines) return 0;
  return lines.reduce((count, line) => count + (deadComponentReason(line) ? 1 : 0), 0);
}

export const DEAD_COMPONENT_LABELS: Record<DeadComponentReason, string> = {
  deleted: 'Deleted part',
  inactive: 'Inactive part',
  // Softer than "not in this company": the API also sends `component_part: null` when it could not
  // render the part, so this label must not assert that the part is foreign.
  not_in_company: 'Part unavailable',
};

export const DEAD_COMPONENT_TITLES: Record<DeadComponentReason, string> = {
  deleted:
    'This component part is deleted. The BOM cannot be released or activated until the line is replaced or removed.',
  inactive:
    'This component part is inactive. The BOM cannot be released or activated until the line is replaced or the part is reactivated.',
  not_in_company:
    'This line names a part that is not available in this company. The BOM cannot be released or activated until the line is replaced or removed.',
};

/** The header banner's sentence for `count` dead lines (count > 0). */
export function deadComponentBannerText(count: number, opts: { isActive?: boolean } = {}): string {
  const lines = `${count} line${count === 1 ? '' : 's'}`;
  const verb = count === 1 ? 'names' : 'name';
  const tail = opts.isActive
    ? 'This BOM stays active, but a new revision cannot be released or activated with them.'
    : 'Replace or remove them (or reactivate the part) before this BOM can be released or activated.';
  return `${lines} ${verb} a deleted, inactive or out-of-company part. ${tail}`;
}

/**
 * How many dead lines a copy toast names before "and N more". Deliberately shorter than the server's
 * 409 detail cap (`DEAD_COMPONENT_DETAIL_LIMIT` = 10): a toast is a glance, the BOM view lists them all.
 */
export const DEAD_COMPONENT_COPY_NOTE_LIMIT = 5;

/** A line's label as the server names it: its item number, else its find number. */
function lineLabel(line: DeadComponentLine): string {
  if (line.item_number != null) return `line ${line.item_number}`;
  if (line.find_number) return `find ${line.find_number}`;
  return 'a line';
}

/**
 * The sentence appended to a copy's toast when the NEW draft carries dead lines, or '' when there
 * are none (or the API predates the field). A copy is never refused for them; release is.
 * A `not_in_company` line is never named by part — the server sends no number for it.
 */
export function deadComponentCopyNote(lines: ReadonlyArray<DeadComponentLine> | null | undefined): string {
  if (!lines || lines.length === 0) return '';
  const count = lines.length;
  const named = lines.slice(0, DEAD_COMPONENT_COPY_NOTE_LIMIT).map(line => {
    const part =
      line.reason === 'not_in_company' ? '' : line.component_part_number ? ` (${line.component_part_number})` : '';
    return `${lineLabel(line)}${part}`;
  });
  const more = count > named.length ? `, and ${count - named.length} more` : '';
  return (
    `${count} copied line${count === 1 ? '' : 's'} ${count === 1 ? 'names' : 'name'} a deleted, inactive or ` +
    `out-of-company part (${named.join(', ')}${more}). Replace ${count === 1 ? 'it' : 'them'} before releasing the new BOM.`
  );
}
