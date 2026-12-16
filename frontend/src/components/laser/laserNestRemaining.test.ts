import { nestEntry } from '../../test-utils/laserNestFixtures';
import { NO_SHEET_SPEC_LABEL, nestIsFinished, sortNestEntries, summarizeLaserNests } from './laserNestRemaining';

describe('summarizeLaserNests', () => {
  it('totals runs and nests, counting only open nests as left', () => {
    const entries = [
      nestEntry('in_progress', { planned_runs: 10, completed_runs: 4 }),
      nestEntry('ready', { planned_runs: 5, completed_runs: 0 }),
      nestEntry('on_hold', { planned_runs: 3, completed_runs: 1 }),
      nestEntry('complete', { planned_runs: 8, completed_runs: 8 }),
      // Closed short: complete with runs remaining is finished, not "left".
      nestEntry('complete', { planned_runs: 4, completed_runs: 2 }),
    ];
    const s = summarizeLaserNests(entries);
    expect(s.runsLeft).toBe(6 + 5 + 2);
    expect(s.runsPlanned).toBe(30);
    expect(s.nestsOpen).toBe(3);
    expect(s.nestsTotal).toBe(5);
    expect(s.cutting).toBe(1);
    expect(s.held).toBe(1);
    expect(s.finishedCount).toBe(2);
    expect(s.finishedRunsCut).toBe(10);
  });

  it('keeps a nest open while its operation is open, even with 0 runs left', () => {
    const cutButOpen = nestEntry('in_progress', { planned_runs: 4, completed_runs: 4 });
    const heldAtZero = nestEntry('on_hold', { planned_runs: 2, completed_runs: 2 });
    expect(nestIsFinished(cutButOpen)).toBe(false);
    expect(nestIsFinished(heldAtZero)).toBe(false);
    const s = summarizeLaserNests([cutButOpen, heldAtZero]);
    expect(s.nestsOpen).toBe(2);
    expect(s.runsLeft).toBe(0);
    expect(s.cutting).toBe(1);
    expect(s.held).toBe(1);
    expect(s.finishedCount).toBe(0);
  });

  it('excludes a cancelled nest from planned, held and open counts', () => {
    const cancelled = nestEntry('on_hold', { planned_runs: 7 }, { cancelled_nest_id: 99 });
    const s = summarizeLaserNests([cancelled, nestEntry('ready', { planned_runs: 2 })]);
    expect(s.held).toBe(0);
    expect(s.nestsTotal).toBe(1);
    expect(s.runsPlanned).toBe(2);
    expect(s.finishedCount).toBe(1);
    expect(nestIsFinished(cancelled)).toBe(true);
  });

  it('groups open nests by sheet spec, most runs left first, with a label for no spec', () => {
    const entries = [
      nestEntry('ready', { planned_runs: 2, material: 'A36', thickness: '0.250', sheet_size: '120 x 60' }),
      nestEntry('ready', { planned_runs: 9, material: '304 SS', thickness: '0.125', sheet_size: '96 x 48' }),
      nestEntry('ready', { planned_runs: 3, material: 'A36', thickness: '0.250', sheet_size: '120 x 60' }),
      nestEntry('ready', { planned_runs: 1, material: null, thickness: null, sheet_size: null }),
      nestEntry('complete', { planned_runs: 50, completed_runs: 50, material: 'AL', thickness: '0.5' }),
    ];
    expect(summarizeLaserNests(entries).bySheet).toEqual([
      { label: '304 SS · 0.125 · 96 x 48', runsLeft: 9, openNests: 1 },
      { label: 'A36 · 0.250 · 120 x 60', runsLeft: 5, openNests: 2 },
      { label: NO_SHEET_SPEC_LABEL, runsLeft: 1, openNests: 1 },
    ]);
  });
});

describe('sortNestEntries', () => {
  it('orders cutting, then ready/pending, then held, each by runs left descending', () => {
    const held = nestEntry('on_hold', { planned_runs: 50 });
    const readySmall = nestEntry('ready', { planned_runs: 2 });
    const pendingBig = nestEntry('pending', { planned_runs: 8 });
    const cutting = nestEntry('in_progress', { planned_runs: 1 });
    const input = [held, readySmall, pendingBig, cutting];
    expect(sortNestEntries(input).map(e => e.nest.id)).toEqual([
      cutting.nest.id,
      pendingBig.nest.id,
      readySmall.nest.id,
      held.nest.id,
    ]);
    expect(input[0]).toBe(held); // pure
  });
});
