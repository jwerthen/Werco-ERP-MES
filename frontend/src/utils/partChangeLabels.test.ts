/** changeItemLabel — what a change-log entry is about, with the component revision snapshot. */
import { changeItemLabel } from './partChangeLabels';

describe('changeItemLabel', () => {
  it('names the whole unit when no item or component is linked', () => {
    expect(changeItemLabel({ find_number: null, component_part_number: null, component_revision: 'B' })).toBe(
      'Whole unit'
    );
  });

  it('adds the component revision snapshot when present', () => {
    expect(
      changeItemLabel({ find_number: '7-1', component_part_number: 'TU-1000-A-7-1', component_revision: 'B' })
    ).toBe('Item 7-1 · TU-1000-A-7-1 (Rev B)');
  });

  it('omits the revision when none (or only whitespace) was snapshotted', () => {
    expect(changeItemLabel({ find_number: '7-1', component_part_number: 'TU-1000-A-7-1' })).toBe(
      'Item 7-1 · TU-1000-A-7-1'
    );
    expect(
      changeItemLabel({ find_number: '7-1', component_part_number: 'TU-1000-A-7-1', component_revision: '  ' })
    ).toBe('Item 7-1 · TU-1000-A-7-1');
  });

  it('a find # alone carries no revision', () => {
    expect(changeItemLabel({ find_number: '7', component_part_number: null, component_revision: 'B' })).toBe('Item 7');
  });
});
