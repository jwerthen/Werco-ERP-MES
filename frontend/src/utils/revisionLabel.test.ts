/**
 * Parity table for `nextRevisionLabel` — the same cases as the backend's pytest for
 * `next_revision_label`. Change both together.
 */
import { nextRevisionLabel, nextRevisionLabelOrBlank } from './revisionLabel';

describe('nextRevisionLabel (parity with the Python next_revision_label)', () => {
  it.each([
    ['A', 'B'],
    ['B', 'C'],
    ['Z', 'AA'],
    ['AZ', 'BA'],
    ['ZZ', 'AAA'],
    ['a', 'b'],
    ['az', 'ba'],
    ['Ab', 'AC'],
    ['1', '2'],
    ['09', '10'],
    ['099', '100'],
    ['9', '10'],
    ['X1', 'X1-2'],
    ['X1-2', 'X1-3'],
    ['A-9', 'A-10'],
    ['-5', '-5-2'],
    ['', 'B'],
    ['   ', 'B'],
    [null, 'B'],
    [undefined, 'B'],
    [' C ', 'D'],
    ['REV-9', 'REV-10'],
    ['ABCDEFGHIJ-2', 'ABCDEFGHIJ-3'],
    ['LONGLABEL1', 'LONGLABEL1-2'],
  ])('%p → %p', (label, expected) => {
    expect(nextRevisionLabel(label as string | null | undefined)).toBe(expected);
  });

  it('defaults to the 20-character document revision column', () => {
    expect(nextRevisionLabel('Z'.repeat(19))).toBe('A'.repeat(20));
    expect(() => nextRevisionLabel('Z'.repeat(20))).toThrow(/no next label within 20/);
    expect(() => nextRevisionLabel('9'.repeat(20))).toThrow(/no next label within 20/);
    expect(nextRevisionLabelOrBlank('Z'.repeat(20))).toBe('');
  });

  it('honours a custom max length (the laser-nest column is 10)', () => {
    expect(() => nextRevisionLabel('ZZZZZZZZZZ', 10)).toThrow(/no next label within 10/);
    expect(() => nextRevisionLabel('9999999999', 10)).toThrow(/no next label within 10/);
    expect(nextRevisionLabel('REV-ALPHA9', 10)).toBe('REV-ALPH-2');
    expect(nextRevisionLabel('ABCDEFGHIJ-2', 10)).toBe('ABCDEFGH-3');
    expect(nextRevisionLabel('X1', 3)).toBe('X-2');
    expect(() => nextRevisionLabel('ZZ', 2)).toThrow();
  });
});
