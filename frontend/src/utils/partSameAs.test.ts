/**
 * Same-as display helpers (Unit Change Log PR 10a). The Part page's counters and the Change Log tab
 * must send the same scope, so the scope lives in one helper. Fictitious data only.
 */
import { changeLogScopeParams, readSameAsFlag, sameAsSiblingCount, siblingLabel } from './partSameAs';
import type { PartSameAsGroup, PartSameAsMember } from '../types/partSameAs';

const member = (part_id: number, part_number: string): PartSameAsMember => ({
  member_id: part_id,
  part_id,
  part_number,
  name: 'Gusset',
  part_type: 'manufactured',
  is_active: true,
  is_deleted: false,
  reason: 'Same DXF',
  added_by: 1,
  added_at: '2026-12-11T15:00:00Z',
});

const group = (members: PartSameAsMember[]): PartSameAsGroup => ({
  id: 9,
  version: 1,
  created_by: 1,
  created_at: '2026-12-11T15:00:00Z',
  updated_at: '2026-12-11T15:00:00Z',
  members,
});

describe('partSameAs helpers', () => {
  it('always includes the component scope (Q9) and same-as only when asked', () => {
    expect(changeLogScopeParams(false)).toEqual({ include_component: true });
    expect(changeLogScopeParams(true)).toEqual({ include_component: true, include_same_as: true });
  });

  it('counts the OTHER members, zero when ungrouped or unknown', () => {
    expect(sameAsSiblingCount(null)).toBe(0);
    expect(sameAsSiblingCount(undefined)).toBe(0);
    expect(sameAsSiblingCount(group([member(21, 'TU-1000-A-29-2')]))).toBe(0);
    expect(
      sameAsSiblingCount(group([member(21, 'TU-1000-A-29-2'), member(22, 'TU-2000-B-31-2'), member(23, 'X')]))
    ).toBe(2);
  });

  it('labels only a sibling row, falling back to the id when the number is missing', () => {
    expect(siblingLabel({ member_part_id: null }, 21)).toBeNull();
    expect(siblingLabel({}, 21)).toBeNull();
    expect(siblingLabel({ member_part_id: 21, member_part_number: 'TU-1000-A-29-2' }, 21)).toBeNull();
    expect(siblingLabel({ member_part_id: 22, member_part_number: 'TU-2000-B-31-2' }, 21)).toBe('TU-2000-B-31-2');
    expect(siblingLabel({ member_part_id: 22, member_part_number: null }, 21)).toBe('part #22');
  });

  it('reads the URL flag only as exactly 1', () => {
    expect(readSameAsFlag(new URLSearchParams('same_as=1'))).toBe(true);
    expect(readSameAsFlag(new URLSearchParams('same_as=true'))).toBe(false);
    expect(readSameAsFlag(new URLSearchParams(''))).toBe(false);
  });
});
