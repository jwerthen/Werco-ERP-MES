import { parseLineCell, splicePrefix, unitComponentPartNumber, unitNumberingProblems } from './unitSetupNumbering';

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
});
