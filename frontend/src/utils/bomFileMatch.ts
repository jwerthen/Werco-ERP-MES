/**
 * Which DIRECT line of a BOM a dropped file belongs to — the matcher behind "Attach files to BOM".
 * Pure: no I/O, no state.
 *
 * The worst failure of the feature is a drawing filed on the wrong part, so every rule here
 * refuses to guess. There is deliberately NO fuzzy, prefix or substring matching, `item_number`
 * (the 10/20/30 sort key) is never a match key, and whenever more than one line could be meant
 * the answer is `ambiguous`, never a pick. The caller asks the user for every `ambiguous` and
 * `unmatched` row.
 *
 * It runs on the direct lines of the BOM being viewed only, never on the explosion: sub-BOMs
 * restart their own find numbering, so a find # is only meaningful within one level.
 *
 * Rules, in order:
 * 1. Normalize the stem: drop the last extension, upper-case, delete quantity phrases
 *    (`QTY 1 PER UNIT`) and revision phrases (`REV B`). "-" is kept (`29-2` is a find #).
 * 2. Item token (`ITEM 29-2`, `ITEM -19-1`, `FIND # 7`, `FN 4`, `ITEM29`): two different values →
 *    ambiguous; one value V → the lines whose find # equals V, segment by segment with leading
 *    zeros dropped (`029-02` = `29-2`). One → matched; several → ambiguous; none but splice pieces
 *    of V (`splice_group` = V, e.g. `ITEM 27` against 27-1..27-4) → ambiguous with the pieces;
 *    otherwise rule 3 decides.
 * 3. Whole-token part / drawing number: the stem split on whitespace and "_" only; a line matches
 *    when its component's part number or drawing number equals one token, or a contiguous run of
 *    tokens rejoined by "_" or " ". One line → matched; several → ambiguous.
 * 4. Rules 2 and 3 naming different lines → ambiguous ("item # and part # disagree").
 * 5. Otherwise unmatched.
 *
 * Phrase deletion treats "_" as a separator (the regex word boundary `\b` does not, so
 * `BRKT_REV B` would otherwise keep its revision phrase), and a `PER <word>` tail stops at "_" so
 * `QTY 1 PER UNIT_ITEM 5` cannot swallow the item token. A removed phrase is replaced by a
 * break (`PHRASE_BREAK`) that neither the item regex nor a token run can cross, so removal never
 * joins the text on either side of it into an item or a part number that was not there.
 */

export interface BomFileMatchLine {
  id: number;
  find_number?: string | null;
  /** The parent find # a splice piece belongs to ('27' for 27-1..27-4); null on ordinary lines. */
  splice_group?: string | null;
  component: {
    id: number;
    part_number?: string | null;
    drawing_number?: string | null;
  };
}

export type BomFileMatchStatus = 'matched' | 'ambiguous' | 'unmatched';
export type BomFileMatchRule = 'item' | 'part_number' | 'drawing_number';

export interface BomFileMatch {
  status: BomFileMatchStatus;
  /** The matched line; set only when `status === 'matched'`. */
  lineId?: number;
  rule: BomFileMatchRule | null;
  /** The find # read from the name (normalized), when exactly one was found. */
  findNumber?: string;
  /** Lines the user should choose among (the matched line alone when matched). */
  candidates: number[];
  reason: string;
}

const SEPARATOR_BEFORE = '(?<![A-Z0-9])';
const SEPARATOR_AFTER = '(?![A-Z0-9])';
const QTY_PHRASE = new RegExp(`${SEPARATOR_BEFORE}QTY\\s*[:#-]?\\s*\\d+(?:\\s*PER\\s+[A-Z0-9]+)?${SEPARATOR_AFTER}`, 'g');
const REV_PHRASE = new RegExp(`${SEPARATOR_BEFORE}REV(?:ISION)?\\s*[-_ ]?[A-Z0-9]{1,3}${SEPARATOR_AFTER}`, 'g');
const ITEM_TOKEN = /(?<![A-Z0-9])(?:ITEM|FIND\s*#?|FN)[\s_#.:]*-?\s*(\d+(?:-\d+)?)(?![0-9])(?!-\d)/g;
const TOKEN_SPLIT = /[\s_]+/;
/**
 * What a removed phrase is replaced with. Neither the item regex (its gap class has no "|") nor a
 * token run (runs are built per "|"-separated segment) can cross it, so deleting a phrase can never
 * join what it separated: `ITEM_QTY 3_5` reads no item, and `ABC REV 1 DEF` is never `ABC_DEF`.
 */
const PHRASE_BREAK = ' | ';
const SEGMENT_SPLIT = '|';
/** A part number longer than this many tokens is not looked for (names are short). */
const MAX_RUN_TOKENS = 12;

/** The file name without its folder and its last extension (`a.b.dxf` → `a.b`). */
export function fileStem(fileName: string): string {
  const base = (fileName ?? '').replace(/\\/g, '/').split('/').pop() ?? '';
  const dot = base.lastIndexOf('.');
  return dot > 0 ? base.slice(0, dot) : base;
}

/** Rule 1: the stem, upper-cased, with quantity and revision phrases removed. "-" is kept. */
export function normalizeStem(fileName: string): string {
  return fileStem(fileName).toUpperCase().replace(QTY_PHRASE, PHRASE_BREAK).replace(REV_PHRASE, PHRASE_BREAK);
}

/** A find # compared segment by segment, leading zeros dropped: ` 029-02 ` → `29-2`. */
export function normalizeFindNumber(value: string | null | undefined): string {
  return (value ?? '')
    .trim()
    .toUpperCase()
    .split('-')
    .map(segment => (/^\d+$/.test(segment) ? segment.replace(/^0+(?=\d)/, '') : segment))
    .join('-');
}

function itemValues(stem: string): string[] {
  const values = new Set<string>();
  ITEM_TOKEN.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = ITEM_TOKEN.exec(stem)) !== null) values.add(normalizeFindNumber(match[1]));
  return Array.from(values);
}

/** Every token and contiguous run of tokens, rejoined by "_" and by " ". */
function tokenRuns(stem: string): Set<string> {
  const runs = new Set<string>();
  // A run never crosses a removed phrase (PHRASE_BREAK): each segment between them is its own name.
  for (const segment of stem.split(SEGMENT_SPLIT)) {
    const tokens = segment.split(TOKEN_SPLIT).filter(Boolean);
    for (let start = 0; start < tokens.length; start += 1) {
      for (let end = start + 1; end <= Math.min(tokens.length, start + MAX_RUN_TOKENS); end += 1) {
        const run = tokens.slice(start, end);
        runs.add(run.join('_'));
        runs.add(run.join(' '));
      }
    }
  }
  return runs;
}

const identifier = (value: string | null | undefined) => (value ?? '').trim().toUpperCase();

interface RuleResult {
  lines: number[];
  rule: BomFileMatchRule | null;
}

function partOrDrawingMatches(stem: string, lines: readonly BomFileMatchLine[]): RuleResult {
  const runs = tokenRuns(stem);
  const matched: number[] = [];
  let rule: BomFileMatchRule | null = null;
  for (const line of lines) {
    const partNumber = identifier(line.component.part_number);
    const drawingNumber = identifier(line.component.drawing_number);
    const byPart = partNumber !== '' && runs.has(partNumber);
    const byDrawing = drawingNumber !== '' && runs.has(drawingNumber);
    if (byPart || byDrawing) {
      matched.push(line.id);
      rule = rule ?? (byPart ? 'part_number' : 'drawing_number');
    }
  }
  return { lines: matched, rule };
}

const unique = (ids: number[]) => Array.from(new Set(ids));

/** Match one file name against the direct lines of one BOM. Never throws. */
export function matchFileToBomLine(fileName: string, lines: readonly BomFileMatchLine[]): BomFileMatch {
  const stem = normalizeStem(fileName ?? '');
  const values = itemValues(stem);
  const byNumber = partOrDrawingMatches(stem, lines);

  if (values.length > 1) {
    const candidates = unique(
      lines.filter(line => values.includes(normalizeFindNumber(line.find_number))).map(line => line.id)
    );
    return { status: 'ambiguous', rule: 'item', candidates, reason: 'Two item numbers in the name.' };
  }

  if (values.length === 1) {
    const value = values[0];
    const exact = lines.filter(line => normalizeFindNumber(line.find_number) === value).map(line => line.id);
    if (exact.length > 1) {
      return {
        status: 'ambiguous',
        rule: 'item',
        findNumber: value,
        candidates: unique([...exact, ...byNumber.lines]),
        reason: `More than one line has find # ${value}.`,
      };
    }
    if (exact.length === 1) {
      const lineId = exact[0];
      if (byNumber.lines.some(id => id !== lineId)) {
        return {
          status: 'ambiguous',
          rule: null,
          findNumber: value,
          candidates: unique([lineId, ...byNumber.lines]),
          reason: 'The item # and the part # in the name point to different lines.',
        };
      }
      return { status: 'matched', lineId, rule: 'item', findNumber: value, candidates: [lineId], reason: `Find # ${value}.` };
    }
    const pieces = lines
      .filter(line => line.splice_group != null && normalizeFindNumber(line.splice_group) === value)
      .map(line => line.id);
    if (pieces.length > 0) {
      return {
        status: 'ambiguous',
        rule: 'item',
        findNumber: value,
        candidates: unique([...pieces, ...byNumber.lines]),
        reason: `Find # ${value} is split into ${pieces.length} pieces; choose one.`,
      };
    }
    // No line carries this find #: the part / drawing number decides, or nothing does.
  }

  const findNumber = values.length === 1 ? values[0] : undefined;
  if (byNumber.lines.length === 1) {
    const lineId = byNumber.lines[0];
    const what = byNumber.rule === 'drawing_number' ? 'Drawing number' : 'Part number';
    return { status: 'matched', lineId, rule: byNumber.rule, findNumber, candidates: [lineId], reason: `${what} in the name.` };
  }
  if (byNumber.lines.length > 1) {
    return {
      status: 'ambiguous',
      rule: byNumber.rule,
      findNumber,
      candidates: byNumber.lines,
      reason: 'The part or drawing number in the name is on more than one line.',
    };
  }
  return {
    status: 'unmatched',
    rule: null,
    findNumber,
    candidates: [],
    reason: findNumber ? `No line has find # ${findNumber}.` : 'No find #, part number or drawing number in the name.',
  };
}
