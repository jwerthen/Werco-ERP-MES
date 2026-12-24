import { formatNestUnits, nestUnitsFingerprint } from './nestUnits';

describe('formatNestUnits', () => {
  it('returns null when nothing is linked', () => {
    expect(formatNestUnits(undefined)).toBeNull();
    expect(formatNestUnits([])).toBeNull();
  });

  it('shows a single unit as part number and name', () => {
    expect(
      formatNestUnits([{ part_id: 1, part_number: 'WERCO-001', part_name: 'Bracket', drawing_number: 'D-1' }])
    ).toEqual({
      label: 'WERCO-001',
      description: 'Bracket',
      title: 'WERCO-001 — Bracket',
    });
  });

  it('compacts several units and lists them all in the title', () => {
    const display = formatNestUnits([
      { part_id: 1, part_number: 'A-1', part_name: 'Alpha' },
      { part_id: 2, part_number: 'B-2', part_name: 'Beta' },
    ]);
    expect(display?.label).toBe('A-1 +1 more');
    expect(display?.title).toBe('A-1 — Alpha\nB-2 — Beta');
  });
});

describe('nestUnitsFingerprint', () => {
  it('is empty when the job has no assembly', () => {
    expect(nestUnitsFingerprint(undefined)).toBe('');
    expect(nestUnitsFingerprint([])).toBe('');
  });

  it('changes when a second unit is added even if the first stays', () => {
    const first = [{ part_id: 90, part_number: 'ASM-100', part_name: 'Panel' }];
    const mixed = [
      { part_id: 90, part_number: 'ASM-100', part_name: 'Panel' },
      { part_id: 91, part_number: 'ASM-200', part_name: 'Bracket' },
    ];
    expect(nestUnitsFingerprint(first)).toBe('90');
    expect(nestUnitsFingerprint(mixed)).toBe('90,91');
    expect(nestUnitsFingerprint(mixed)).not.toBe(nestUnitsFingerprint(first));
  });

  it('ignores unit order', () => {
    expect(
      nestUnitsFingerprint([
        { part_id: 91, part_number: 'ASM-200', part_name: 'Bracket' },
        { part_id: 90, part_number: 'ASM-100', part_name: 'Panel' },
      ])
    ).toBe('90,91');
  });
});
