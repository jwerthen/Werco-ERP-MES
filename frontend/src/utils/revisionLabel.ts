/**
 * The revision label after a given one — transcribed from the backend's
 * `next_revision_label` (`app/services/revision_labels.py`, re-exported from
 * `laser_nest_revision_service`). Pure.
 *
 * - Letters only: the next in A, B, ... Z, AA, AB ... AZ, BA ... ZZ, AAA (lower case kept when the
 *   whole label is lower case, else upper case).
 * - Digits only (a legacy label like `1`): the next number, zero padding kept (`09` → `10`).
 * - Anything else: a `-2` suffix, then `-3` ... (`X1` → `X1-2` → `X1-3`), the base shortened if
 *   needed so the result fits `maxLength`.
 * - Blank / null reads as `A` (the column default), so its next is `B`.
 *
 * Throws when a letters-only or digits-only label has no next label within `maxLength`
 * (twenty Zs); the server answers 409 there. The parity table in `revisionLabel.test.ts`
 * holds the same cases as the backend's pytest — change both together.
 *
 * In the UI this only PRE-FILLS a revision field; the user can edit it and the server's
 * revision rules (label unused in the chain) stay the authority.
 */

/** A document revision label's column width (the backend's `DEFAULT_REVISION_LABEL_MAX_LENGTH`). */
export const REVISION_LABEL_MAX_LENGTH = 20;

const NUMBERED_SUFFIX = /^(.*)-(\d+)$/;
const ASCII_LETTERS = /^[A-Za-z]+$/;
const ASCII_DIGITS = /^[0-9]+$/;

export function nextRevisionLabel(
  label: string | null | undefined,
  maxLength: number = REVISION_LABEL_MAX_LENGTH
): string {
  const current = (label ?? '').trim() || 'A';
  let result: string;
  if (ASCII_LETTERS.test(current)) {
    const digits = Array.from(current.toUpperCase()).map(char => char.charCodeAt(0) - 64);
    let index = digits.length - 1;
    while (index >= 0) {
      if (digits[index] < 26) {
        digits[index] += 1;
        break;
      }
      digits[index] = 1;
      index -= 1;
    }
    if (index < 0) digits.unshift(1);
    result = digits.map(digit => String.fromCharCode(64 + digit)).join('');
    // Python's str.islower(): every cased character is lower case (all of them are cased here).
    if (current === current.toLowerCase()) result = result.toLowerCase();
  } else if (ASCII_DIGITS.test(current)) {
    // BigInt so a long digit run increments exactly, as Python's int does.
    result = (BigInt(current) + BigInt(1)).toString().padStart(current.length, '0');
  } else {
    const match = NUMBERED_SUFFIX.exec(current);
    let base: string;
    let number: bigint;
    if (match && match[1]) {
      base = match[1];
      number = BigInt(match[2]) + BigInt(1);
    } else {
      base = current;
      number = BigInt(2);
    }
    const suffix = `-${number.toString()}`;
    return base.slice(0, Math.max(0, maxLength - suffix.length)) + suffix;
  }
  if (result.length > maxLength) {
    throw new Error(`Revision label '${current}' has no next label within ${maxLength} characters`);
  }
  return result;
}

/** `nextRevisionLabel`, or '' when the label has run out of room (the user then types one). */
export function nextRevisionLabelOrBlank(label: string | null | undefined): string {
  try {
    return nextRevisionLabel(label);
  } catch {
    return '';
  }
}

/**
 * The part revision door's label rule (`part_revision_service.REVISION_LABEL_PATTERN`): 1-5 letters
 * or digits. A part's revision passes through the door only with such a label.
 */
export const PART_REVISION_LABEL = /^[A-Za-z0-9]{1,5}$/;

/**
 * Whether a part's RECORDED revision is a label the BOM copy (`POST /parts/{id}/bom-revision-copy`)
 * accepts: trimmed, then the door's rule. A blank revision is NOT read as `A` here — the copy refuses
 * it (409), so the UI must not offer it.
 */
export function isValidPartRevisionLabel(revision: string | null | undefined): boolean {
  return PART_REVISION_LABEL.test((revision ?? '').trim());
}

/**
 * The BOM copy's `reason` limit (`schemas/bom_revision.BOMRevisionCopyRequest.reason`, which takes
 * `REASON_MAX_LENGTH` from `backend/app/schemas/part_revision.py`; a backend test holds the two equal). Over it the server answers 422, so a reason built from another
 * one (the 4c follow-up prefixes the bump reason) is cut to fit.
 */
export const BOM_COPY_REASON_MAX_LENGTH = 2000;

/** Revision labels compared the way the server does (`same_revision_label`): trimmed, case-folded. */
export function sameRevisionLabel(a: string | null | undefined, b: string | null | undefined): boolean {
  return (a ?? '').trim().toUpperCase() === (b ?? '').trim().toUpperCase();
}
