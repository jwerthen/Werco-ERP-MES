/**
 * The BOM file matcher. Every example of the PR 3d brief's table is a case here, plus property
 * checks: it never matches by substring and never chooses among more than one line.
 * All data is fictitious.
 */
import { BomFileMatchLine, matchFileToBomLine, normalizeFindNumber, normalizeStem } from './bomFileMatch';

let nextId = 1;
const line = (
  find_number: string | null,
  component: { part_number?: string; drawing_number?: string | null } = {},
  splice_group: string | null = null
): BomFileMatchLine => {
  const id = nextId++;
  return {
    id,
    find_number,
    splice_group,
    component: { id: 1000 + id, part_number: component.part_number ?? `ACME-${id}00`, drawing_number: component.drawing_number ?? null },
  };
};

beforeEach(() => {
  nextId = 1;
});

describe('matchFileToBomLine — the brief examples', () => {
  it('PART-B_ITEM 29-2_OUTER.dxf → matched 29-2', () => {
    const target = line('29-2');
    const result = matchFileToBomLine('PART-B_ITEM 29-2_OUTER.dxf', [line('29'), target, line('29-1')]);
    expect(result).toMatchObject({ status: 'matched', lineId: target.id, rule: 'item', findNumber: '29-2' });
  });

  it('ITEM -19-1_TOP.dxf → matched 19-1', () => {
    const target = line('19-1');
    expect(matchFileToBomLine('ITEM -19-1_TOP.dxf', [target, line('19')])).toMatchObject({
      status: 'matched',
      lineId: target.id,
    });
  });

  it('ANGLE _ITEM 123_QTY 1 PER UNIT.dxf → matched 123', () => {
    const target = line('123');
    expect(matchFileToBomLine('ANGLE _ITEM 123_QTY 1 PER UNIT.dxf', [line('1'), target])).toMatchObject({
      status: 'matched',
      lineId: target.id,
    });
  });

  it('99XX-J FD-ITEM -32-1_x.dxf → matched 32-1', () => {
    const target = line('32-1');
    expect(matchFileToBomLine('99XX-J FD-ITEM -32-1_x.dxf', [line('32'), target, line('36')])).toMatchObject({
      status: 'matched',
      lineId: target.id,
    });
  });

  it('ITEM 2.dxf against 29 and 2-1 → unmatched (never a prefix, never a substring)', () => {
    expect(matchFileToBomLine('ITEM 2.dxf', [line('29'), line('2-1')])).toMatchObject({
      status: 'unmatched',
      candidates: [],
    });
  });

  it('ITEM 27.dxf against splice pieces 27-1..27-4 only → ambiguous with the 4 pieces', () => {
    const pieces = ['27-1', '27-2', '27-3', '27-4'].map(find => line(find, {}, '27'));
    const result = matchFileToBomLine('ITEM 27.dxf', [line('26'), ...pieces]);
    expect(result.status).toBe('ambiguous');
    expect(result.lineId).toBeUndefined();
    expect(result.candidates).toEqual(pieces.map(piece => piece.id));
  });

  it('BRKT_REV B_ITEM 4.pdf → matched 4', () => {
    const target = line('4');
    expect(matchFileToBomLine('BRKT_REV B_ITEM 4.pdf', [target, line('2')])).toMatchObject({
      status: 'matched',
      lineId: target.id,
    });
  });

  it('PANEL REV 12.step against find 12 → unmatched (no item token; the revision "12" is not taken)', () => {
    expect(matchFileToBomLine('PANEL REV 12.step', [line('12', { part_number: '12' })])).toMatchObject({
      status: 'unmatched',
    });
  });

  it('QTY 6_ITEM 7.dxf against 6 and 7 → matched 7', () => {
    const target = line('7');
    expect(matchFileToBomLine('QTY 6_ITEM 7.dxf', [line('6'), target])).toMatchObject({
      status: 'matched',
      lineId: target.id,
    });
  });

  it('ITEM 3_ITEM 5.dxf → ambiguous (two item numbers)', () => {
    const three = line('3');
    const five = line('5');
    const result = matchFileToBomLine('ITEM 3_ITEM 5.dxf', [three, five]);
    expect(result.status).toBe('ambiguous');
    expect(result.reason).toMatch(/two item numbers/i);
    expect(result.candidates.sort()).toEqual([three.id, five.id].sort());
  });

  it('ITEM 3_and_ITEM 3.dxf → matched 3 (the same value twice is one value)', () => {
    const target = line('3');
    expect(matchFileToBomLine('ITEM 3_and_ITEM 3.dxf', [target])).toMatchObject({ status: 'matched', lineId: target.id });
  });

  it('ITEM 8.dxf against two lines with find 8 → ambiguous', () => {
    const a = line('8');
    const b = line('8');
    const result = matchFileToBomLine('ITEM 8.dxf', [a, b]);
    expect(result.status).toBe('ambiguous');
    expect(result.candidates).toEqual([a.id, b.id]);
  });

  it('SYSTEM 4.dxf → unmatched', () => {
    expect(matchFileToBomLine('SYSTEM 4.dxf', [line('4')]).status).toBe('unmatched');
  });

  it('ITEM29.dxf → matched 29', () => {
    const target = line('29');
    expect(matchFileToBomLine('ITEM29.dxf', [target])).toMatchObject({ status: 'matched', lineId: target.id });
  });

  it('ITEM 029-02.dxf against 29-2 → matched (leading zeros per segment)', () => {
    const target = line('29-2');
    expect(matchFileToBomLine('ITEM 029-02.dxf', [target])).toMatchObject({ status: 'matched', lineId: target.id });
  });

  it('ITEM 1-2-3.dxf against 1-2 → unmatched', () => {
    expect(matchFileToBomLine('ITEM 1-2-3.dxf', [line('1-2'), line('1')]).status).toBe('unmatched');
  });

  it('WP-1001_BASE.step against component WP-1001 → matched by part number', () => {
    const target = line('10', { part_number: 'WP-1001' });
    expect(matchFileToBomLine('WP-1001_BASE.step', [line('20'), target])).toMatchObject({
      status: 'matched',
      lineId: target.id,
      rule: 'part_number',
    });
  });

  it('WP-10012_BASE.step against component WP-1001 → unmatched', () => {
    expect(matchFileToBomLine('WP-10012_BASE.step', [line('10', { part_number: 'WP-1001' })]).status).toBe('unmatched');
  });

  it('XWP-1001.dxf against component WP-1001 → unmatched', () => {
    expect(matchFileToBomLine('XWP-1001.dxf', [line('10', { part_number: 'WP-1001' })]).status).toBe('unmatched');
  });

  it('DWG 55-100.pdf with drawing 55-100 on two components → ambiguous', () => {
    const a = line('10', { drawing_number: '55-100' });
    const b = line('20', { drawing_number: '55-100' });
    const result = matchFileToBomLine('DWG 55-100.pdf', [a, b]);
    expect(result).toMatchObject({ status: 'ambiguous', rule: 'drawing_number', candidates: [a.id, b.id] });
  });

  it('ITEM 9_WP-1001.dxf with find 9 on another component → ambiguous (item # and part # disagree)', () => {
    const nine = line('9', { part_number: 'ACME-100' });
    const wp = line('10', { part_number: 'WP-1001' });
    const result = matchFileToBomLine('ITEM 9_WP-1001.dxf', [nine, wp]);
    expect(result.status).toBe('ambiguous');
    expect(result.reason).toMatch(/different lines/);
    expect(result.candidates).toEqual([nine.id, wp.id]);
  });

  it('noextension → handled, no crash', () => {
    expect(() => matchFileToBomLine('noextension', [line('1')])).not.toThrow();
    expect(matchFileToBomLine('noextension', [line('1')]).status).toBe('unmatched');
    expect(matchFileToBomLine('', []).status).toBe('unmatched');
    expect(matchFileToBomLine('.dxf', [line('1')]).status).toBe('unmatched');
  });
});

describe('matchFileToBomLine — more rules', () => {
  it('matches by drawing number', () => {
    const target = line('10', { part_number: 'ACME-100', drawing_number: 'DWG-77' });
    expect(matchFileToBomLine('DWG-77 sheet 1.pdf', [target, line('20')])).toMatchObject({
      status: 'matched',
      lineId: target.id,
      rule: 'drawing_number',
    });
  });

  it('matches a part number written as a run of tokens joined by "_" or " "', () => {
    const target = line('10', { part_number: 'WP 1001 A' });
    expect(matchFileToBomLine('WP_1001_A_flat.dxf', [target])).toMatchObject({ status: 'matched', lineId: target.id });
    expect(matchFileToBomLine('WP 1001 A.dxf', [target])).toMatchObject({ status: 'matched', lineId: target.id });
    expect(matchFileToBomLine('WP_1001_AB.dxf', [target]).status).toBe('unmatched');
  });

  it('a part number with "." is one token (only the last extension is dropped)', () => {
    const target = line('10', { part_number: 'WP-1001.5' });
    expect(matchFileToBomLine('WP-1001.5_BASE.dxf', [target])).toMatchObject({ status: 'matched', lineId: target.id });
  });

  it('an item # that agrees with the part # matches', () => {
    const target = line('9', { part_number: 'WP-1001' });
    expect(matchFileToBomLine('ITEM 9_WP-1001.dxf', [target, line('10')])).toMatchObject({
      status: 'matched',
      lineId: target.id,
      rule: 'item',
    });
  });

  it('an item # no line carries lets the part # decide', () => {
    const target = line('10', { part_number: 'WP-1001' });
    expect(matchFileToBomLine('ITEM 99_WP-1001.dxf', [target])).toMatchObject({
      status: 'matched',
      lineId: target.id,
      rule: 'part_number',
      findNumber: '99',
    });
  });

  it('the same part on two lines is ambiguous, not a pick', () => {
    const a = line('10', { part_number: 'WP-1001' });
    const b = line('20', { part_number: 'WP-1001' });
    expect(matchFileToBomLine('WP-1001.dxf', [a, b])).toMatchObject({ status: 'ambiguous', candidates: [a.id, b.id] });
  });

  it('a splice piece (splice_group set) makes a bare item # ambiguous, never a pick', () => {
    expect(matchFileToBomLine('ITEM 2.dxf', [line('2-1', {}, '2')])).toMatchObject({ status: 'ambiguous' });
  });

  it('reads FIND # and FN as item tokens', () => {
    const target = line('14');
    expect(matchFileToBomLine('BASE FIND # 14.pdf', [target])).toMatchObject({ status: 'matched', lineId: target.id });
    expect(matchFileToBomLine('BASE_FN14.pdf', [target])).toMatchObject({ status: 'matched', lineId: target.id });
  });

  it('a QTY phrase never swallows a following item token', () => {
    const target = line('5');
    expect(matchFileToBomLine('QTY 1 PER UNIT_ITEM 5.dxf', [line('1'), target])).toMatchObject({
      status: 'matched',
      lineId: target.id,
    });
  });

  it('ignores a line with no find number for the item rule', () => {
    expect(matchFileToBomLine('ITEM 5.dxf', [line(null), line('')]).status).toBe('unmatched');
  });
});

describe('matchFileToBomLine — properties', () => {
  it('never matches by substring: a part number inside a longer token is not a match', () => {
    const lines = [line('10', { part_number: 'WP-1001' }), line('20', { part_number: 'ACME-100' })];
    for (const name of ['WP-10010.dxf', 'AWP-1001.dxf', 'WP-1001X.dxf', 'ACME-1000_WP-100.dxf', 'XACME-100.pdf']) {
      expect(matchFileToBomLine(name, lines).status).toBe('unmatched');
    }
  });

  it('never matches an item # by prefix or substring', () => {
    const lines = [line('12'), line('21'), line('1-2'), line('112')];
    for (const name of ['ITEM 1.dxf', 'ITEM 2.dxf', 'ITEM 11.dxf', 'SUBITEM 12.dxf']) {
      expect(matchFileToBomLine(name, lines).status).toBe('unmatched');
    }
  });

  it('never chooses among more than one line: matched always has exactly one candidate', () => {
    const lines = [
      line('8'),
      line('8'),
      line('9', { part_number: 'WP-1001' }),
      line('10', { part_number: 'WP-1001' }),
      line('11', { drawing_number: 'DWG-1' }),
      line('12', { drawing_number: 'DWG-1' }),
    ];
    const names = ['ITEM 8.dxf', 'WP-1001.dxf', 'DWG-1.pdf', 'ITEM 11_WP-1001.dxf', 'ITEM 9.dxf', 'ITEM 12.pdf'];
    for (const name of names) {
      const result = matchFileToBomLine(name, lines);
      if (result.status === 'matched') {
        expect(result.candidates).toEqual([result.lineId]);
      } else {
        expect(result.lineId).toBeUndefined();
      }
    }
    expect(matchFileToBomLine('ITEM 8.dxf', lines).status).toBe('ambiguous');
    expect(matchFileToBomLine('WP-1001.dxf', lines).status).toBe('ambiguous');
    expect(matchFileToBomLine('DWG-1.pdf', lines).status).toBe('ambiguous');
    expect(matchFileToBomLine('ITEM 11_WP-1001.dxf', lines).status).toBe('ambiguous');
  });

  it('never matches by item_number (only find_number is read)', () => {
    // The input shape carries no item_number at all; a "10" token is not a find # match.
    expect(matchFileToBomLine('10.dxf', [line('A')]).status).toBe('unmatched');
  });
});

describe('normalizers', () => {
  it('normalizeFindNumber drops leading zeros per segment and keeps letters', () => {
    expect(normalizeFindNumber(' 029-02 ')).toBe('29-2');
    expect(normalizeFindNumber('0')).toBe('0');
    expect(normalizeFindNumber('00-0a')).toBe('0-0A');
  });

  it('normalizeStem keeps "-" and removes qty and revision phrases', () => {
    expect(normalizeStem('wp-1001_rev b_qty 2.dxf').replace(/\s+/g, ' ').trim()).toBe('WP-1001_ | _ |');
    expect(normalizeStem('PANEL REVISION-C.pdf').replace(/\s+/g, ' ').trim()).toBe('PANEL |');
  });

  it.each(['ITEM_QTY 3_5.dxf', 'ITEM_REV B_7.dxf'])('a removed phrase never creates an item token: %s', name => {
    const lines = [line('3'), line('5'), line('7')];
    expect(matchFileToBomLine(name, lines)).toMatchObject({ status: 'unmatched' });
  });

  it('a removed phrase never joins the tokens it separated into a part number', () => {
    const lines = [line('10', { part_number: 'ABC_DEF' })];
    expect(matchFileToBomLine('ABC REV 1 DEF.pdf', lines)).toMatchObject({ status: 'unmatched' });
    expect(matchFileToBomLine('ABC_DEF REV 1.pdf', lines)).toMatchObject({ status: 'matched', lineId: lines[0].id });
  });
});
