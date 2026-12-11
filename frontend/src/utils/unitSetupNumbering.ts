/**
 * Unit Setup numbering — the client's DISPLAY copy of the server rule.
 *
 * The server is authoritative: with `number_components_from_drawing` on it
 * computes every component part number itself and ignores whatever part number
 * the client sends. These helpers exist only so the review table can show the
 * planner, before Create, the numbers the server is going to mint, and so the
 * wizard can point at a row the server would refuse 422 (blank / duplicate find
 * #, a number over the column length) instead of failing the whole commit.
 *
 * Mirrors `backend/app/services/bom_line_sourcing.py::splice_prefix` and the
 * PR 4b numbering helper `unit_component_part_number(drawing, find)`.
 */

/** `parts.part_number` is String(100). */
export const PART_NUMBER_MAX_LENGTH = 100;
/** `bom_items.find_number` / `splice_group` are String(20). */
export const FIND_NUMBER_MAX_LENGTH = 20;

/** `{drawing}-{find}`, trimmed; `null` when either half is blank. */
export function unitComponentPartNumber(
  drawing: string | null | undefined,
  find: string | null | undefined
): string | null {
  const d = (drawing ?? '').trim();
  const f = (find ?? '').trim();
  if (!d || !f) return null;
  return `${d}-${f}`;
}

/** The find number up to its first `-`, or `null` when it has none (server `splice_prefix`). */
export function splicePrefix(find: string | null | undefined): string | null {
  const text = (find ?? '').trim();
  if (!text.includes('-')) return null;
  const prefix = text.split('-', 1)[0].trim();
  return prefix || null;
}

/**
 * Hardware and consumables are never numbered `{drawing}-{find}` (owner
 * decision Q2): bolts, nuts and primer keep a SHARED Werco number — an existing
 * part is reused, or the server generates a Werco number — so stock and
 * purchasing are not split per unit. Mirrors the server's
 * `SHARED_STOCK_LINE_TYPES` (`bom_import_service.py`).
 */
export const SHARED_STOCK_LINE_TYPES: ReadonlySet<string> = new Set(['hardware', 'consumable']);

export function isSharedNumberLine(lineType: string | null | undefined): boolean {
  return SHARED_STOCK_LINE_TYPES.has((lineType ?? '').trim().toLowerCase());
}

export interface UnitItemTypeRow {
  item_type?: string | null;
  line_type?: string | null;
  sourcing?: string | null;
  customer_supplied?: boolean | null;
}

/**
 * The item type a Unit Setup row commits as: the stated one, else the server's
 * blank default (`_unit_item_type`) — BUY for a line bought by its nature
 * (shared hardware / consumable, customer-supplied, outsourced), MAKE for
 * everything else (D1). Used for both the table's display and the commit body,
 * so the client never sends a MAKE the server would refuse on an outsourced line.
 */
export function unitDefaultItemType(row: UnitItemTypeRow): string {
  const stated = (row.item_type ?? '').trim().toLowerCase();
  if (stated) return stated;
  const sourcing = (row.sourcing ?? '').trim().toLowerCase();
  if (
    isSharedNumberLine(row.line_type) ||
    row.customer_supplied ||
    sourcing === 'outsourced' ||
    sourcing === 'customer_supplied'
  ) {
    return 'buy';
  }
  return 'make';
}

/**
 * Read an ITEM NO / line cell. Only a whole number is a line sequence; anything
 * else (`18a`, `29-2`) is the item number AS PRINTED and belongs in the find #.
 * `parseInt('18a')` is 18 and `parseInt('29-2')` is 29, which is how the old
 * mapping silently renumbered those rows.
 */
export function parseLineCell(raw: string): { lineNumber: number | null; findNumber: string | null } {
  const text = raw.trim();
  if (!text) return { lineNumber: null, findNumber: null };
  if (/^\d+(\.0+)?$/.test(text)) return { lineNumber: parseInt(text, 10), findNumber: null };
  return { lineNumber: null, findNumber: text };
}

export interface UnitNumberingRow {
  find_number?: string | null;
  line_type?: string | null;
  sourcing?: string | null;
  customer_supplied?: boolean | null;
}

/**
 * Everything the server would refuse 422 in numbering mode, as sentences that
 * name the row. Empty array = nothing the client can see is wrong.
 */
export function unitNumberingProblems(
  drawing: string | null | undefined,
  rows: UnitNumberingRow[],
  options: { reconcile?: boolean } = {}
): string[] {
  const problems: string[] = [];
  if (!(drawing ?? '').trim()) {
    problems.push('Enter the drawing # — component numbers are built from it.');
  }
  const seen = new Map<string, number>();
  rows.forEach((row, idx) => {
    const rowLabel = `Row ${idx + 1}`;
    if (
      isSharedNumberLine(row.line_type) &&
      (row.customer_supplied || (row.sourcing ?? '').trim().toLowerCase() === 'customer_supplied')
    ) {
      problems.push(
        `${rowLabel}: a ${(row.line_type ?? '').trim().toLowerCase()} line uses a shared stock number and cannot be customer-supplied.`
      );
    }
    const find = (row.find_number ?? '').trim();
    if (!find) {
      if (options.reconcile) {
        problems.push(`${rowLabel} has no find # — a re-run matches lines by find #, so every row needs one.`);
      } else if (!isSharedNumberLine(row.line_type)) {
        problems.push(`${rowLabel} has no find # to number it from.`);
      }
      return;
    }
    if (find.length > FIND_NUMBER_MAX_LENGTH) {
      problems.push(`${rowLabel}: find # "${find}" is longer than ${FIND_NUMBER_MAX_LENGTH} characters.`);
    }
    // Case-folded, like the server (`find.upper()`): 18a and 18A are one find #.
    const folded = find.toUpperCase();
    const first = seen.get(folded);
    if (first !== undefined) {
      problems.push(`${rowLabel}: find # "${find}" is already used on row ${first + 1}.`);
    } else {
      seen.set(folded, idx);
    }
    if (!isSharedNumberLine(row.line_type)) {
      const number = unitComponentPartNumber(drawing, find);
      if (number && number.length > PART_NUMBER_MAX_LENGTH) {
        problems.push(`${rowLabel}: part number "${number}" is longer than ${PART_NUMBER_MAX_LENGTH} characters.`);
      }
    }
  });
  return problems;
}
