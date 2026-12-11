import {
  isSharedNumberLine,
  parseLineCell,
  splicePrefix,
  unitComponentPartNumber,
  unitDefaultItemType,
  unitNumberingProblems,
} from './unitSetupNumbering';

// Fictitious drawing / find numbers only: this repository is public.
describe('unitSetupNumbering', () => {
  it('numbers a component {drawing}-{find}, splice pieces included', () => {
    expect(unitComponentPartNumber('ZZ-100-TEST-A', '18a')).toBe('ZZ-100-TEST-A-18a');
    expect(unitComponentPartNumber(' ZZ-100-TEST-A ', ' 29-2 ')).toBe('ZZ-100-TEST-A-29-2');
    expect(unitComponentPartNumber('', '5')).toBeNull();
    expect(unitComponentPartNumber('ZZ-100-TEST-A', '  ')).toBeNull();
  });

  it('derives the splice group from the find number like the server', () => {
    expect(splicePrefix('29-2')).toBe('29');
    expect(splicePrefix('18a')).toBeNull();
    expect(splicePrefix('-2')).toBeNull();
    expect(splicePrefix(undefined)).toBeNull();
  });

  it('reads only a whole number as a line sequence', () => {
    expect(parseLineCell('30')).toEqual({ lineNumber: 30, findNumber: null });
    expect(parseLineCell('30.0')).toEqual({ lineNumber: 30, findNumber: null });
    // parseInt would have made these 18 and 29.
    expect(parseLineCell('18a')).toEqual({ lineNumber: null, findNumber: '18a' });
    expect(parseLineCell('29-2')).toEqual({ lineNumber: null, findNumber: '29-2' });
    expect(parseLineCell('  ')).toEqual({ lineNumber: null, findNumber: null });
  });

  it('names every row the server would refuse 422', () => {
    expect(unitNumberingProblems('', [{ find_number: '1' }])).toEqual([
      'Enter the drawing # — component numbers are built from it.',
    ]);
    expect(
      unitNumberingProblems('ZZ-100-TEST-A', [
        { find_number: '1' },
        { find_number: '' },
        { find_number: '1' },
        { find_number: '', line_type: 'hardware' },
      ])
    ).toEqual(['Row 2 has no find # to number it from.', 'Row 3: find # "1" is already used on row 1.']);
    expect(unitNumberingProblems('Z'.repeat(98), [{ find_number: '12' }])).toEqual([
      `Row 1: part number "${'Z'.repeat(98)}-12" is longer than 100 characters.`,
    ]);
    expect(unitNumberingProblems('ZZ-100-TEST-A', [{ find_number: 'X'.repeat(21) }])[0]).toMatch(
      /longer than 20 characters/
    );
    // Hardware is never numbered from the drawing, so its length is not checked against it.
    expect(unitNumberingProblems('Z'.repeat(98), [{ find_number: '12', line_type: 'hardware' }])).toEqual([]);
  });

  it('treats hardware AND consumables as shared-number lines, like the server', () => {
    expect(isSharedNumberLine('hardware')).toBe(true);
    expect(isSharedNumberLine(' Consumable ')).toBe(true);
    expect(isSharedNumberLine('component')).toBe(false);
    expect(isSharedNumberLine(undefined)).toBe(false);
    // A consumable with no find # is not a numbering problem, and is not drawing-numbered.
    expect(unitNumberingProblems('Z'.repeat(98), [{ find_number: '', line_type: 'consumable' }])).toEqual([]);
    expect(unitNumberingProblems('Z'.repeat(98), [{ find_number: '12', line_type: 'consumable' }])).toEqual([]);
  });

  it('defaults a blank item type the way the server does (_unit_item_type)', () => {
    expect(unitDefaultItemType({})).toBe('make');
    expect(unitDefaultItemType({ line_type: 'component' })).toBe('make');
    expect(unitDefaultItemType({ line_type: 'hardware' })).toBe('buy');
    expect(unitDefaultItemType({ line_type: 'consumable' })).toBe('buy');
    expect(unitDefaultItemType({ sourcing: 'outsourced' })).toBe('buy');
    expect(unitDefaultItemType({ sourcing: 'customer_supplied' })).toBe('buy');
    expect(unitDefaultItemType({ customer_supplied: true })).toBe('buy');
    // A stated type always wins.
    expect(unitDefaultItemType({ item_type: 'Phantom', line_type: 'hardware' })).toBe('phantom');
  });

  it('folds case on duplicate find numbers and needs a find # on every row for a re-run', () => {
    expect(unitNumberingProblems('ZZ-100-TEST-A', [{ find_number: '18a' }, { find_number: '18A' }])).toEqual([
      'Row 2: find # "18A" is already used on row 1.',
    ]);
    expect(
      unitNumberingProblems('ZZ-100-TEST-A', [{ find_number: '', line_type: 'hardware' }], { reconcile: true })
    ).toEqual(['Row 1 has no find # — a re-run matches lines by find #, so every row needs one.']);
  });

  it('refuses a customer-supplied shared line, like the server', () => {
    expect(
      unitNumberingProblems('ZZ-100-TEST-A', [
        { find_number: '40', line_type: 'hardware', customer_supplied: true },
        { find_number: '41', line_type: 'consumable', sourcing: 'customer_supplied' },
        { find_number: '5', line_type: 'component', customer_supplied: true },
      ])
    ).toEqual([
      'Row 1: a hardware line uses a shared stock number and cannot be customer-supplied.',
      'Row 2: a consumable line uses a shared stock number and cannot be customer-supplied.',
    ]);
  });
});
