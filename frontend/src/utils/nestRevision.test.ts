/**
 * nestRevision — the 409 markers and the spelling-insensitive comparison the replace
 * dialog relies on.
 */

import {
  RUNS_STARTED_MARKER,
  STALE_TEMPLATE_MARKER,
  isRunsStartedRefusal,
  isStaleTemplateRefusal,
  nestValuesEquivalent,
} from './nestRevision';

// The texts as the backend builds them (laser_nest_revision_service.py), fictitious names.
const STALE_DETAIL =
  "Template 'Bracket nest group' was changed by someone else since you loaded it (refreshed, or a nest in it " +
  'replaced). Reload it to see the plan it holds now, then try again.';
const RUNS_DETAIL =
  'Laser nest 4471 has 2 of 10 runs recorded (operation in_progress). Replacing it changes the program for the ' +
  'runs still to cut; the record keeps what was already cut. Confirm with acknowledge_runs_started=true to ' +
  'replace it anyway.';
const MISMATCH_DETAIL =
  'That work-order nest replacement is not of nest 4471: it replaced a different PDF / CNC number. Apply it ' +
  'only to the template nests it lists under matching_templates, or upload the new PDF instead.';

describe('409 markers', () => {
  it('appear in the backend texts they mirror', () => {
    expect(STALE_DETAIL).toContain(STALE_TEMPLATE_MARKER);
    expect(RUNS_DETAIL).toContain(RUNS_STARTED_MARKER);
  });

  it('recognize only their own 409', () => {
    expect(isStaleTemplateRefusal(409, STALE_DETAIL)).toBe(true);
    expect(isStaleTemplateRefusal(409, MISMATCH_DETAIL)).toBe(false);
    expect(isStaleTemplateRefusal(409, RUNS_DETAIL)).toBe(false);
    expect(isStaleTemplateRefusal(400, STALE_DETAIL)).toBe(false);

    expect(isRunsStartedRefusal(409, RUNS_DETAIL)).toBe(true);
    expect(isRunsStartedRefusal(409, STALE_DETAIL)).toBe(false);
    expect(isRunsStartedRefusal(undefined, RUNS_DETAIL)).toBe(false);
  });
});

describe('nestValuesEquivalent', () => {
  it('ignores whitespace and case', () => {
    expect(nestValuesEquivalent('material', ' a36 ', 'A36')).toBe(true);
    expect(nestValuesEquivalent('sheet_size', '60  X 120', '60 x 120')).toBe(true);
    expect(nestValuesEquivalent('material', '304 SS', 'A36')).toBe(false);
  });

  it('compares planned runs and thickness numerically', () => {
    expect(nestValuesEquivalent('thickness', '0.25', '0.250')).toBe(true);
    expect(nestValuesEquivalent('thickness', '.25', '0.250')).toBe(true);
    expect(nestValuesEquivalent('planned_runs', '10.0', '10')).toBe(true);
    expect(nestValuesEquivalent('thickness', '0.188', '0.1875')).toBe(false);
  });

  it('falls back to text for a non-numeric thickness, and never compares CNC numbers as numbers', () => {
    expect(nestValuesEquivalent('thickness', '10 GA', '10 ga')).toBe(true);
    expect(nestValuesEquivalent('thickness', '10 GA', '0.135')).toBe(false);
    expect(nestValuesEquivalent('cnc_number', '0471', '471')).toBe(false);
  });
});
