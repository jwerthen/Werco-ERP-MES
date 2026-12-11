import { diffNestParts, nestPartsDiffIsEmpty, nestPartsDiffLineText } from './nestPartsDiff';

describe('diffNestParts', () => {
  it('keys by find number and reports added, removed and quantity changes', () => {
    const diff = diffNestParts(
      [
        { find_number: '7', sheet_qty: 4, total_qty: 8 },
        { find_number: '9', sheet_qty: 2, total_qty: 2 },
        { find_number: '12', sheet_qty: 1, total_qty: 1 },
      ],
      [
        { find_number: '7', sheet_qty: 6, total_qty: 8 },
        { find_number: '12', sheet_qty: 1, total_qty: 1 },
        { find_number: '27-1', sheet_qty: 2, total_qty: 4 },
      ]
    );
    expect(diff.added.map(line => line.find_number)).toEqual(['27-1']);
    expect(diff.removed.map(line => line.find_number)).toEqual(['9']);
    expect(diff.changed.map(change => [change.before.sheet_qty, change.after.sheet_qty])).toEqual([[4, 6]]);
    expect(diff.unchanged).toBe(1);
    expect(nestPartsDiffIsEmpty(diff)).toBe(false);
  });

  it('falls back to the reference for a row with no find number, case-insensitively', () => {
    const diff = diffNestParts(
      [{ reference: 'zz-100-test-a bracket', sheet_qty: 1 }],
      [{ reference: 'ZZ-100-TEST-A BRACKET', sheet_qty: 1 }]
    );
    expect(nestPartsDiffIsEmpty(diff)).toBe(true);
  });

  it('labels a line by find number and part number', () => {
    expect(nestPartsDiffLineText({ find_number: '7', label: 'ZZ-100-TEST-A-7' })).toBe('#7 ZZ-100-TEST-A-7');
    expect(nestPartsDiffLineText({ reference: 'ZZ-100-TEST-A BRACKET' })).toBe('ZZ-100-TEST-A BRACKET');
  });
});
