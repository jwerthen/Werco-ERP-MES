/**
 * The nest-parts review helpers (PR 6b): proposal vs commitment, and what survives a re-match.
 * Fictitious data only.
 */

import {
  acceptSuggestedParts,
  canOfferAiRead,
  isAiReadTable,
  markAiRead,
  countNestParts,
  mergeRematchedParts,
  partDecisions,
  toEditableParts,
} from './nestPartsReview';
import type { NestPartRowPreview, NestPartsTablePreview } from '../../types/nestParts';

const row = (overrides: Partial<NestPartRowPreview>): NestPartRowPreview => ({
  row_index: 1,
  label_no: 1,
  reference_raw: 'ZZ-100-TEST-A ITEM 7',
  find_number: '7',
  flags: [],
  sheet_qty: 4,
  total_qty: 8,
  missing_qty: 0,
  status: 'unmatched',
  candidates: [],
  ...overrides,
});

const table = (rows: NestPartRowPreview[]): NestPartsTablePreview => ({
  text_found: true,
  table_found: true,
  job: 'ZZ-100-TEST-A-CPI000001',
  cnc_number: '99001',
  runs: 2,
  cnc_mismatch: false,
  rows,
  warnings: [],
  unit: null,
  unit_candidates: [],
});

const PROPOSED = row({ row_index: 1, status: 'proposed', part_id: 71 });
const OPEN = row({ row_index: 2, find_number: '27', status: 'unmatched', reason: 'splice_pieces' });

describe('nestPartsReview', () => {
  it('treats an exact match as a suggestion that sends no decision', () => {
    const parts = toEditableParts(table([PROPOSED, OPEN]));
    expect(parts.map(part => part.source)).toEqual(['suggested', 'none']);
    expect(partDecisions(parts)).toEqual([]);
    expect(countNestParts(parts)).toEqual({ total: 2, confirmed: 0, suggested: 1, unmatched: 1 });
  });

  it('accept-all commits only the suggestions', () => {
    const parts = acceptSuggestedParts(toEditableParts(table([PROPOSED, OPEN])));
    expect(partDecisions(parts)).toEqual([{ row_index: 1, part_id: 71, confirm: true }]);
  });

  it('serializes a clear as no part and no confirm', () => {
    const parts = toEditableParts(table([PROPOSED])).map(part => ({
      ...part,
      part_id: null,
      source: 'cleared' as const,
    }));
    expect(partDecisions(parts)).toEqual([{ row_index: 1, part_id: null, confirm: false }]);
  });

  it('keeps the planner’s decisions across a re-match only while the unit is unchanged (Q3)', () => {
    const decided = acceptSuggestedParts(toEditableParts(table([PROPOSED, OPEN])));
    const rematched = table([row({ row_index: 1, status: 'unmatched' }), OPEN]);
    expect(partDecisions(mergeRematchedParts(decided, rematched, true))).toEqual([
      { row_index: 1, part_id: 71, confirm: true },
    ]);
    expect(partDecisions(mergeRematchedParts(decided, rematched, false))).toEqual([]);
  });
});

describe('AI read helpers (PR 6d)', () => {
  const blank: NestPartsTablePreview = {
    text_found: false,
    table_found: false,
    cnc_mismatch: false,
    rows: [],
    warnings: [],
    unit_candidates: [],
  };

  it('offers the AI read only for a text-less PDF with no rows, once', () => {
    expect(canOfferAiRead(blank)).toBe(true);
    expect(canOfferAiRead({ ...blank, text_found: true })).toBe(false);
    expect(canOfferAiRead({ ...blank, rows: [row({})] })).toBe(false);
    expect(canOfferAiRead({ ...blank, source: 'ai' })).toBe(false);
    expect(canOfferAiRead(null)).toBe(false);
  });

  it('marks an AI read; its proposals stay suggestions, never decisions', () => {
    const marked = markAiRead({ ...blank, rows: [row({ status: 'proposed', part_id: 9 })] });
    expect(isAiReadTable(marked)).toBe(true);
    expect(marked.rows[0].match_source).toBe('ai');
    expect(partDecisions(toEditableParts(marked))).toEqual([]);
  });
});
