import { formatNestUnits, laserAssemblyFingerprint, nestUnitsFingerprint } from './nestUnits';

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

describe('laserAssemblyFingerprint', () => {
  const panel = { part_id: 90, part_number: 'ASM-100', part_name: 'Panel' };
  const bracket = { part_id: 91, part_number: 'ASM-200', part_name: 'Bracket' };

  it('falls back to the job union when the payload has no nests', () => {
    expect(laserAssemblyFingerprint({ nest_units: [panel] })).toBe('90');
  });

  it('changes when one nest is retagged even if the job union stays the same', () => {
    const before = laserAssemblyFingerprint({
      nest_units: [panel, bracket],
      operations: [
        { laser_nest: { id: 501, nest_units: [panel] } },
        { laser_nest: { id: 502, nest_units: [panel, bracket] } },
      ],
    });
    const after = laserAssemblyFingerprint({
      nest_units: [panel, bracket],
      operations: [
        { laser_nest: { id: 501, nest_units: [bracket] } },
        { laser_nest: { id: 502, nest_units: [panel, bracket] } },
      ],
    });
    expect(before).not.toBe(after);
    expect(before.startsWith('90,91#')).toBe(true);
    expect(after.startsWith('90,91#')).toBe(true);
  });

  it('ignores nest order', () => {
    expect(
      laserAssemblyFingerprint({
        nest_units: [panel, bracket],
        operations: [
          { laser_nest: { id: 502, nest_units: [bracket] } },
          { laser_nest: { id: 501, nest_units: [panel] } },
        ],
      })
    ).toBe(
      laserAssemblyFingerprint({
        nest_units: [bracket, panel],
        operations: [
          { laser_nest: { id: 501, nest_units: [panel] } },
          { laser_nest: { id: 502, nest_units: [bracket] } },
        ],
      })
    );
  });
});
