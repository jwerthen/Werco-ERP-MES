import { releasePayload, stampNewLineRelease, suggestedReleaseMode } from './bomRelease';

describe('suggestedReleaseMode', () => {
  it('suggests skip for buy, hardware-like categories, and supplied or outsourced lines', () => {
    expect(suggestedReleaseMode({ itemType: 'buy', lineType: 'component' })).toBe('skip');
    expect(suggestedReleaseMode({ itemType: 'make', lineType: 'hardware' })).toBe('skip');
    expect(suggestedReleaseMode({ itemType: 'make', lineType: 'consumable' })).toBe('skip');
    expect(suggestedReleaseMode({ itemType: 'make', lineType: 'reference' })).toBe('skip');
    expect(suggestedReleaseMode({ itemType: 'make', lineType: 'component', sourcing: 'customer_supplied' })).toBe(
      'skip'
    );
    expect(suggestedReleaseMode({ itemType: 'make', lineType: 'component', sourcing: 'outsourced' })).toBe('skip');
  });

  it('leaves a manufactured component unset, including a laser blank', () => {
    expect(suggestedReleaseMode({ itemType: 'make', lineType: 'component', sourcing: 'in_house' })).toBeNull();
    expect(suggestedReleaseMode({})).toBeNull();
  });
});

describe('releasePayload', () => {
  it('sends null for unset and drops a group that skip must not carry', () => {
    expect(releasePayload('', 'BRAKE')).toEqual({ release_mode: null, release_group: null });
    expect(releasePayload('skip', 'LASER')).toEqual({ release_mode: 'skip', release_group: null });
    expect(releasePayload('batch', '  ROLL ')).toEqual({ release_mode: 'batch', release_group: 'ROLL' });
    expect(releasePayload('batch', '   ')).toEqual({ release_mode: 'batch', release_group: null });
  });
});

describe('stampNewLineRelease', () => {
  const draft = { item_type: 'make', line_type: 'component', release_mode: '', release_group: '' };

  it('suggests skip for a purchased part and does not overwrite a choice the planner made', () => {
    expect(stampNewLineRelease(draft, { part_type: 'purchased' }, false).release_mode).toBe('skip');
    const chosen = stampNewLineRelease(
      { ...draft, release_mode: 'batch', release_group: 'BRAKE' },
      { part_type: 'purchased' },
      true
    );
    expect(chosen.release_mode).toBe('batch');
    expect(chosen.release_group).toBe('BRAKE');
    expect(chosen.item_type).toBe('buy');
  });

  it('leaves a manufactured in-house part unset', () => {
    const stamped = stampNewLineRelease(draft, { part_type: 'manufactured' }, false);
    expect(stamped.release_mode).toBe('');
    expect(stamped.item_type).toBe('make');
  });

  it('suggests skip for a customer-supplied manufactured part', () => {
    expect(
      stampNewLineRelease(draft, { part_type: 'manufactured', customer_supplied: true }, false).release_mode
    ).toBe('skip');
  });
});
